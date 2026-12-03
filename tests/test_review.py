"""M2 review GUI (TR-M2-REVIEW): override actions, the review server and its guards."""
from __future__ import annotations

import http.client
import json
import threading

import pytest

from techbook.convert import OverrideError, apply_overrides, convert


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
    from techbook.review.server import ReviewApp, make_server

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
    from techbook.review.server import ReviewApp, ReviewError

    out, pdf = book
    other = tmp_path / "other.pdf"
    other.write_bytes(pdf.read_bytes() + b"\n% changed\n")
    with pytest.raises(ReviewError):
        ReviewApp(out, other)


def test_security_server_binds_to_loopback_only(book):
    from techbook.review.server import ReviewApp, make_server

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
