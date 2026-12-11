"""M2 review GUI (TR-M2-REVIEW): override actions, the review server and its guards."""
from __future__ import annotations

import http.client
import json
import re
import shutil
import threading
import zipfile

import pytest

from pubify.convert import OverrideError, apply_overrides, block_target, convert, epub_path, rebuild_options


def _blk(bid, kind, page, text):
    return {"id": bid, "kind": kind, "source_spans": [{"page_index": page, "bbox": [50, 100, 400, 120], "order": 0}], "links": {},
            "qa": {"status": "NOT_EVALUATED", "checks": []}, "provenance": {"engine": "native", "engine_version": "0", "transforms": []},
            "content": {"text": text}}


def _doc(*overrides):
    return {"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": "a" * 64,
            "overrides": [dict(o, id=f"ov-{k}", reason="test", author="t") for k, o in enumerate(overrides, 1)]}


def _ir():
    return {"document": {"source_sha256": "a" * 64}, "blocks": [
        _blk("p0-b0001", "paragraph", 0, "첫 문단 제목두 번째 문단의 시작"),
        _blk("p0-b0002", "paragraph", 0, "끊긴 문단의 앞부분이고"),
        _blk("p1-b0001", "paragraph", 1, "뒷부분이 다음 쪽에 있다."),
    ]}


def test_overrides_merge_and_split():
    """split cuts at a character position with a deterministic id for the second part;
    merge_next joins a block with the next one and keeps both source spans."""
    ir = _ir()
    ledger = apply_overrides(ir, _doc({"action": "split", "block_id": "p0-b0001", "at": 7},
                                      {"action": "merge_next", "block_id": "p0-b0002"},
                                      {"action": "set_kind", "block_id": "p0-b0001", "kind": "heading"}))
    assert [(b["id"], b["kind"], b["content"]["text"]) for b in ir["blocks"]] == [
        ("p0-b0001", "heading", "첫 문단 제목"),
        ("p0-b0001s1", "paragraph", "두 번째 문단의 시작"),
        ("p0-b0002", "paragraph", "끊긴 문단의 앞부분이고뒷부분이 다음 쪽에 있다."),  # Hangul joins Hangul without a space, as in the pipeline
    ]
    assert [s["page_index"] for s in ir["blocks"][2]["source_spans"]] == [0, 1]
    assert [r["action"] for r in ledger] == ["split", "merge_next", "set_kind"]
    assert ledger[1]["before"]["merged"]["id"] == "p1-b0001"


def test_overrides_reject_bad_split_and_merge_at_the_end():
    with pytest.raises(OverrideError):
        apply_overrides(_ir(), _doc({"action": "split", "block_id": "p0-b0001", "at": 999}))
    with pytest.raises(OverrideError):
        apply_overrides(_ir(), _doc({"action": "merge_next", "block_id": "p1-b0001"}))


@pytest.fixture(scope="module")
def book(synthetic_dir, tmp_path_factory):
    out = tmp_path_factory.mktemp("review") / "book"
    convert(synthetic_dir / "text_mixed.pdf", out, tables="native", epubcheck=False)
    return out, synthetic_dir / "text_mixed.pdf"


@pytest.fixture()
def server(book, tmp_path):
    from pubify.review.server import ReviewApp, make_server

    out, pdf = book
    app = ReviewApp(out, pdf, tables="native", author="tester", convert_opts={"epubcheck": False})
    if app.overrides_path.exists():
        app.overrides_path.unlink()
    srv = make_server(app, 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield app, srv.server_address[1]
    srv.shutdown()
    srv.server_close()
    if app.overrides_path.exists():
        app.overrides_path.unlink()


def _req(port, method, path, body=None, token=None, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    headers = {"Host": host or f"127.0.0.1:{port}"}
    if token:
        headers["X-Review-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    payload = r.read()
    conn.close()
    return r.status, r.getheader("Content-Type"), payload


def test_server_serves_page_book_and_source_images(server):
    app, port = server
    status, ctype, page = _req(port, "GET", "/")
    assert status == 200 and "text/html" in ctype and app.token.encode() in page
    status, _, raw = _req(port, "GET", "/api/book")
    data = json.loads(raw)
    assert status == 200 and data["blocks"] and data["pages"] and data["overrides"] == []
    first = data["pages"][0]["index"]
    status, ctype, png = _req(port, "GET", f"/api/page/{first}.png")
    assert status == 200 and ctype == "image/png" and png[:8] == b"\x89PNG\r\n\x1a\n"


def test_server_records_corrections_and_rebuilds(server):
    app, port = server
    data = json.loads(_req(port, "GET", "/api/book")[2])
    para = next(b for b in data["blocks"] if b["kind"] == "paragraph" and b["editable"])
    status, _, raw = _req(port, "POST", "/api/overrides", {"action": "replace_text", "block_id": para["id"], "text": "고친 문장."}, token=app.token)
    assert status == 200 and json.loads(raw)["author"] == "tester"
    stored = json.loads(app.overrides_path.read_text(encoding="utf-8"))
    assert stored["source_sha256"] == app.sha and stored["overrides"][0]["text"] == "고친 문장."
    app.rebuild(wait=True)
    assert app.status["state"] == "done", app.status
    rebuilt = json.loads(_req(port, "GET", "/api/book")[2])
    assert next(b for b in rebuilt["blocks"] if b["id"] == para["id"])["text"] == "고친 문장."
    ov = rebuilt["overrides"][0]["id"]
    assert _req(port, "POST", f"/api/overrides/{ov}/delete", {}, token=app.token)[0] == 200
    assert json.loads(app.overrides_path.read_text(encoding="utf-8"))["overrides"] == []


def test_security_host_token_and_routes(server):
    """Only localhost hosts, a token on every write, and only the server's own routes."""
    app, port = server
    assert _req(port, "GET", "/api/book", host="evil.example:80")[0] == 403
    assert _req(port, "GET", "/", host=f"attacker.test:{port}")[0] == 403
    assert _req(port, "POST", "/api/overrides", {"action": "drop", "block_id": "x"})[0] == 403
    assert _req(port, "POST", "/api/overrides", {"action": "drop", "block_id": "x"}, token="wrong")[0] == 403
    assert _req(port, "POST", "/api/rebuild", {})[0] == 403
    assert _req(port, "GET", "/api/page/../../content.json")[0] == 404
    assert _req(port, "GET", "/content.json")[0] == 404
    assert _req(port, "PUT", "/api/overrides", {}, token=app.token)[0] == 405
    assert _req(port, "POST", "/api/overrides", {"action": "rm -rf"}, token=app.token)[0] == 400
    assert not app.overrides_path.exists()


def test_security_rejects_a_pdf_that_is_not_the_source(book, tmp_path):
    from pubify.review.server import ReviewApp, ReviewError

    out, pdf = book
    other = tmp_path / "other.pdf"
    other.write_bytes(pdf.read_bytes() + b"\n% changed\n")
    with pytest.raises(ReviewError):
        ReviewApp(out, other)


def test_security_server_binds_to_loopback_only(book):
    from pubify.review.server import ReviewApp, make_server

    out, pdf = book
    srv = make_server(ReviewApp(out, pdf, tables="native"), 0)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


def test_server_refuses_a_page_rerun_mixed_with_corrections_on_that_page(server):
    """A page re-run replaces all its blocks: a correction to one of them and the re-run of
    its page cannot both be recorded, in either order."""
    app, port = server
    data = json.loads(_req(port, "GET", "/api/book")[2])
    para = next(b for b in data["blocks"] if b["kind"] == "paragraph")
    page = para["spans"][0]["page"]
    assert _req(port, "POST", "/api/overrides", {"action": "drop", "block_id": para["id"]}, token=app.token)[0] == 200
    status, _, raw = _req(port, "POST", "/api/overrides", {"action": "reparse_page", "page_index": page, "engine": "docling"}, token=app.token)
    assert status == 400 and "undo" in json.loads(raw)["error"]
    other = next(p["index"] for p in data["pages"] if p["index"] != page)
    assert _req(port, "POST", "/api/overrides", {"action": "reparse_page", "page_index": other, "engine": "docling"}, token=app.token)[0] == 200
    blk = next(b for b in data["blocks"] if b["spans"][0]["page"] == other)
    assert _req(port, "POST", "/api/overrides", {"action": "drop", "block_id": blk["id"]}, token=app.token)[0] == 400


def test_an_editable_block_is_served_whole(book, tmp_path):
    """The editor saves the text the page was given, so a long paragraph or listing is
    not cut for the page: a cut one lost its end on the first save."""
    from pubify.review.server import ReviewApp

    out, pdf = book
    copy = tmp_path / "book"
    shutil.copytree(out, copy)
    doc = json.loads((copy / "content.json").read_text(encoding="utf-8"))
    para = next(b for b in doc["ir"]["blocks"] if b["kind"] == "paragraph")
    code = next(b for b in doc["ir"]["blocks"] if b["kind"] == "code")
    para["content"]["text"] = "가" * 5008 + "끝"
    code["content"]["logical_text"] = "x = 1\n" * 900 + "last = 2\n"
    (copy / "content.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    served = {b["id"]: b for b in ReviewApp(copy, pdf).book()["blocks"]}
    assert served[para["id"]]["editable"] and served[para["id"]]["text"] == para["content"]["text"]
    assert served[code["id"]]["editable"] and served[code["id"]]["text"] == code["content"]["logical_text"]


def _qa(out):
    return json.loads((out / "qa-report.json").read_text(encoding="utf-8"))


def _opf(out, tag):
    with zipfile.ZipFile(epub_path(out)) as z:
        opf = z.read(next(n for n in z.namelist() if n.endswith(".opf"))).decode("utf-8")
    return re.findall(rf"<dc:{tag}[^>]*>([^<]*)<", opf)


def test_a_rebuild_builds_the_book_the_way_it_was_converted(synthetic_dir, tmp_path):
    """A rebuild from the review page asks for what the conversion was asked for (ADR-074):
    it used to convert every page with the default profile and the PDF's own title."""
    from pubify.review.server import ReviewApp

    pdf, out = synthetic_dir / "text_mixed.pdf", tmp_path / "book"
    convert(pdf, out, pages=[0, 1], tables="native", epubcheck=False, title="내 제목", authors=["지은이"], profile="compact", tier=2)
    before = _qa(out)
    assert before["build"] == {"title": "내 제목", "authors": ["지은이"], "profile": "compact", "tier": 2, "tiers_file": None, "ocr": None}
    app = ReviewApp(out, pdf, convert_opts={"epubcheck": False})
    app.rebuild(wait=True)
    assert app.status["state"] == "done", app.status
    after = _qa(out)
    for key in ("pages", "build", "profile", "tier", "config_hash"):
        assert after[key] == before[key], key
    assert after["tables_hybrid"]["mode"] == "native"
    assert _opf(out, "title") == ["내 제목"] and _opf(out, "creator") == ["지은이"]


def test_a_rebuild_does_not_turn_a_forced_book_back_into_a_kept_pdf(synthetic_dir, tmp_path):
    """A keep-as-PDF book converted with --force stays a converted book when it is
    rebuilt: the rebuild used to leave only kept-pdf.json and report success."""
    from pubify.review.server import ReviewApp

    pdf, out = tmp_path / "book.pdf", tmp_path / "out"
    shutil.copy2(synthetic_dir / "text_mixed.pdf", pdf)
    (tmp_path / "techbook-tiers.json").write_text(json.dumps({"schema": "techbook.tiers", "schema_version": "0.1", "books": {"book.pdf": 3}}),
                                                  encoding="utf-8")
    convert(pdf, out, tables="native", epubcheck=False)
    assert (out / "kept-pdf.json").exists() and not (out / "content.json").exists()
    convert(pdf, out, tables="native", epubcheck=False, force=True)
    app = ReviewApp(out, pdf, convert_opts={"epubcheck": False})
    app.rebuild(wait=True)
    assert app.status["state"] == "done", app.status
    assert (out / "content.json").exists() and epub_path(out).is_file() and not (out / "kept-pdf.json").exists()
    assert _qa(out)["tier"]["applied"] == 3


def test_rebuild_options_of_a_report_from_before_the_build_record(tmp_path):
    """An older QA report has no ``build`` record: the rebuild takes what it holds."""
    report = {"pages": [0, 2], "writer": "direct", "tables_hybrid": {"mode": "hybrid"}, "tier": {"applied": 1},
              "profile": {"name": "compact", "sha256": "0" * 64}}
    (tmp_path / "qa-report.json").write_text(json.dumps(report), encoding="utf-8")
    assert rebuild_options(tmp_path) == {"pages": [0, 2], "writer": "direct", "tables": "hybrid", "title": None, "authors": None,
                                         "profile": "compact", "tier": 1, "tiers_file": None, "force": True, "ocr": None}
    report["profile"]["name"] = "my-own-file"  # a profile file that is not recorded cannot be loaded again
    (tmp_path / "qa-report.json").write_text(json.dumps(report), encoding="utf-8")
    assert rebuild_options(tmp_path)["profile"] is None


def test_a_correction_is_applied_only_to_the_block_it_was_written_for():
    """Block ids count the blocks of a page (ADR-075): when the engine reads the page
    another way, the id of a correction can name another block. With a target the
    correction is set aside and the others apply; text is not replaced in the wrong place."""
    was = _ir()
    doc = _doc({"action": "replace_text", "block_id": "p0-b0002", "text": "고친 문단.", "target": block_target(was["blocks"][1])},
               {"action": "set_kind", "block_id": "p1-b0001", "kind": "heading", "target": block_target(was["blocks"][2])},
               {"action": "drop", "block_id": "p0-b0009", "target": block_target(was["blocks"][0])})
    now = _ir()
    now["blocks"][1]["content"]["text"] = "엔진이 이제 다른 문단을 이 번호로 읽는다."
    held = []
    ledger = apply_overrides(now, doc, held)
    assert now["blocks"][1]["content"]["text"] == "엔진이 이제 다른 문단을 이 번호로 읽는다."
    assert [(r["override_id"], r["action"]) for r in ledger] == [("ov-2", "set_kind")] and now["blocks"][2]["kind"] == "heading"
    assert [(h["override_id"], h["block_id"]) for h in held] == [("ov-1", "p0-b0002"), ("ov-3", "p0-b0009")]
    assert "other text" in held[0]["reason"] and "no longer in the book" in held[1]["reason"]


def test_corrections_written_one_after_another_on_one_block_all_apply():
    """A target is the block as the reviewer saw it: as the engine made it (two
    corrections before a rebuild) or as an earlier correction left it (after one)."""
    first = _ir()["blocks"][0]
    seen_after = {"kind": "paragraph", "content": {"text": "첫 문단 제목"}}
    doc = _doc({"action": "split", "block_id": "p0-b0001", "at": 7, "target": block_target(first)},
               {"action": "set_kind", "block_id": "p0-b0001", "kind": "heading", "target": block_target(first)},       # before a rebuild
               {"action": "replace_text", "block_id": "p0-b0001", "text": "새 제목", "target": block_target(seen_after)},  # after it
               {"action": "set_kind", "block_id": "p0-b0001s1", "kind": "list",
                "target": block_target({"kind": "paragraph", "content": {"text": "두 번째 문단의 시작"}})})
    ir, held = _ir(), []
    apply_overrides(ir, doc, held)
    assert held == []
    assert [(b["id"], b["kind"], b["content"]["text"]) for b in ir["blocks"][:2]] == [
        ("p0-b0001", "heading", "새 제목"), ("p0-b0001s1", "list", "두 번째 문단의 시작")]


def test_the_review_page_records_the_target_and_shows_what_was_held(synthetic_dir, tmp_path):
    """The page stores what each corrected block was; a rebuild applies the corrections
    again and again, and reports one whose block is no longer the same."""
    from pubify.review.server import ReviewApp

    pdf, copy = synthetic_dir / "text_mixed.pdf", tmp_path / "book"
    convert(pdf, copy, tables="native", epubcheck=False)
    app = ReviewApp(copy, pdf, convert_opts={"epubcheck": False})
    paras = [b for b in app.book()["blocks"] if b["kind"] == "paragraph" and b["editable"]]
    stored = {b["id"]: b for b in json.loads((copy / "content.json").read_text(encoding="utf-8"))["ir"]["blocks"]}
    one = app.add_override({"action": "replace_text", "block_id": paras[0]["id"], "text": "고친 문장."})
    assert one["target"] == block_target(stored[paras[0]["id"]])
    app.rebuild(wait=True)
    app.add_override({"action": "set_kind", "block_id": paras[0]["id"], "kind": "heading"})  # written for the corrected block
    app.rebuild(wait=True)
    app.rebuild(wait=True)
    assert app.status["state"] == "done" and app.book()["held"] == [] and len(_qa(copy)["overrides_applied"]) == 2
    # the same id comes to name other text (as after a change of engine rules)
    doc = json.loads(app.overrides_path.read_text(encoding="utf-8"))
    doc["overrides"].append({"id": "ov-stale", "action": "replace_text", "block_id": paras[1]["id"], "text": "엉뚱한 곳에 들어갈 글.",
                             "reason": "r", "author": "t", "target": {"kind": "paragraph", "sha256": "0" * 64}})
    app.overrides_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    app.rebuild(wait=True)
    after = app.book()
    assert app.status["state"] == "done", app.status
    assert [h["override_id"] for h in after["held"]] == ["ov-stale"]
    assert next(b for b in after["blocks"] if b["id"] == paras[1]["id"])["text"] == paras[1]["text"]
    assert next(b for b in after["blocks"] if b["id"] == paras[0]["id"])["text"] == "고친 문장."
    app.overrides_path.unlink()


def test_a_rebuild_keeps_the_report_of_the_model_review(synthetic_dir, tmp_path):
    """A rebuild replaces the book folder; the model review's report (what it corrected
    and what it could not) stays in it for the person who reviews next."""
    from pubify.review.server import ReviewApp

    pdf, out = synthetic_dir / "text_mixed.pdf", tmp_path / "book"
    convert(pdf, out, tables="native", epubcheck=False)
    (out / "model-review.json").write_text('{"unresolved": [{"page_index": 1, "problem": "p"}]}', encoding="utf-8")
    (out / "stray.txt").write_text("x", encoding="utf-8")
    app = ReviewApp(out, pdf, convert_opts={"epubcheck": False})
    app.rebuild(wait=True)
    assert app.status["state"] == "done", app.status
    assert json.loads((out / "model-review.json").read_text(encoding="utf-8"))["unresolved"][0]["problem"] == "p"
    assert not (out / "stray.txt").exists()


def test_the_review_page_gets_what_the_model_review_could_not_correct(book, tmp_path):
    """The model review leaves its open points in model-review.json; the page lists
    them with their page and block (ADR-079). A broken or missing file gives none."""
    from pubify.review.server import ReviewApp

    out, pdf = book
    copy = tmp_path / "book"
    shutil.copytree(out, copy)
    app = ReviewApp(copy, pdf)
    assert app.book()["unresolved"] == []
    (copy / "model-review.json").write_text(json.dumps({"accepted": [], "unresolved": [
        {"page_index": 1, "block_id": "p1-b0002", "problem": "각주 번호가 본문과 이어지지 않음"},
        {"page_index": 0, "problem": "x" * 3000}, {"page_index": "2", "problem": "no page"}, "junk"]}), encoding="utf-8")
    got = app.book()["unresolved"]
    assert got[0] == {"page": 1, "block_id": "p1-b0002", "problem": "각주 번호가 본문과 이어지지 않음"}
    assert got[1]["block_id"] is None and len(got[1]["problem"]) == 1000 and len(got) == 2
    (copy / "model-review.json").write_text("{not json", encoding="utf-8")
    assert app.book()["unresolved"] == []



def _code(bid, page, text, ann=()):
    b = _blk(bid, "code", page, "")
    b["content"] = {"logical_text": text, "observed_text": text, "normalization_log": [], "annotations": list(ann), "line_count": text.count("\n"),
                    "leading_whitespace_signature": []}
    return b


def _listing_ir():
    return {"document": {"source_sha256": "a" * 64}, "pages": [{"page_index": 0}, {"page_index": 1}], "blocks": [
        _blk("p0-b0001", "paragraph", 0, "본문"),
        _code("p0-b0002", 0, "class A {\n    f();\n"),
        _blk("p0-b0003", "page_artifact", 0, "12"),
        _blk("p1-b0001", "footnote", 1, "1) 각주"),
        _code("p1-b0002", 1, "    g();\n}\n", ann=[{"kind": "callout", "text": "❶", "line": 0}]),
        _blk("p1-b0003", "paragraph", 1, "다음 본문"),
    ]}


def test_a_listing_in_two_blocks_is_joined_by_a_correction():
    """ADR-112: what the rules leave apart, a reviewer joins: merge_next on a code block
    takes the code block after it, past the page number and the footnotes between."""
    from pubify import cleanup
    from pubify.review import model

    ir = _listing_ir()
    assert cleanup.listing_seams(ir) == [("p0-b0002", "p1-b0002")]
    hints = model.source_hints(None, ir, [])
    assert "merge_next" in hints["p0-b0002"][0] and "p1-b0002" in hints["p0-b0002"][0]

    accepted, rejected = model.translate(ir, [{"action": "merge_next", "block_id": "p0-b0002"},
                                              {"action": "merge_next", "block_id": "p1-b0002"}], "m")
    assert [a["block_id"] for a in accepted] == ["p0-b0002"] and len(rejected) == 1  # no code after the second one

    ledger = apply_overrides(ir, _doc({"action": "merge_next", "block_id": "p0-b0002"}))
    joined = next(b for b in ir["blocks"] if b["id"] == "p0-b0002")
    assert joined["content"]["logical_text"] == "class A {\n    f();\n    g();\n}\n"
    assert joined["content"]["annotations"] == [{"kind": "callout", "text": "❶", "line": 2}]
    assert [s["page_index"] for s in joined["source_spans"]] == [0, 1]
    assert [b["id"] for b in ir["blocks"]] == ["p0-b0001", "p0-b0002", "p0-b0003", "p1-b0001", "p1-b0003"]
    assert ledger[0]["before"]["merged"]["id"] == "p1-b0002" and cleanup.listing_seams(ir) == []
    with pytest.raises(OverrideError):  # code is not joined with prose
        apply_overrides(_listing_ir(), _doc({"action": "merge_next", "block_id": "p1-b0002"}))
