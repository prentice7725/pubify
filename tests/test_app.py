"""The converter app (ADR-059): upload a PDF, convert it in the background, download
the EPUB; 127.0.0.1 only, writes need the page's token."""
from __future__ import annotations

import http.client
import json
import zipfile
from pathlib import Path
from urllib.parse import quote

import pytest

from pubify.app.server import AppError, Library, clean_name, make_server


def test_clean_name_keeps_a_plain_name_and_drops_the_rest():
    assert clean_name("클라우드 책.pdf") == "클라우드 책.pdf"
    assert clean_name(r"..\..\evil.PDF") == "evil.pdf"
    assert clean_name("a/b:c*d?.pdf") == "b_c_d_.pdf"
    assert clean_name("CON.pdf") == "book-CON.pdf" and clean_name("") == "book.pdf" and clean_name(" . ") == "book.pdf"
    assert len(clean_name("x" * 400 + ".pdf")) == 124


def _lib(tmp_path):
    return Library(tmp_path / "lib", tables="native", convert_opts={"epubcheck": False})


def test_library_converts_an_upload_once(synthetic_dir, tmp_path):
    import io

    lib = _lib(tmp_path)
    data = (synthetic_dir / "text_mixed.pdf").read_bytes()
    book_id = lib.add("내 책.pdf", io.BytesIO(data), len(data))
    assert lib.add("again.pdf", io.BytesIO(data), len(data)) == book_id  # the same PDF is the same book
    assert lib.books()[0]["state"] == "new" and lib.books()[0]["name"] == "내 책.pdf"
    with pytest.raises(AppError):
        lib.add("x.pdf", io.BytesIO(b"hello"), 5)
    assert not [p for p in lib.root.iterdir() if p.name.startswith(".upload")]
    lib.enqueue(book_id)
    lib.wait()
    book = lib.books()[0]
    assert book["state"] == "done" and book["conformance"] == "NOT_RUN" and book["epub_size"] > 0
    epub, name = lib.epub(book_id)
    assert name == "내 책.epub" and zipfile.is_zipfile(epub)
    with pytest.raises(AppError):
        lib.enqueue(book_id, profile="huge")


def _request(port, method, path, body=None, headers=None, host=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    h = {"Host": host or f"127.0.0.1:{port}"}
    h.update(headers or {})
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, dict(r.getheaders()), data


def test_the_server_uploads_converts_and_serves_the_epub(synthetic_dir, tmp_path):
    import threading

    lib = _lib(tmp_path)
    server, token = make_server(lib)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        status, _, page = _request(port, "GET", "/")
        assert status == 200 and token.encode() in page
        assert _request(port, "GET", "/", host="evil.example:80")[0] == 403  # DNS rebinding
        pdf = (synthetic_dir / "text_mixed.pdf").read_bytes()
        assert _request(port, "POST", "/api/upload", pdf, {"X-File-Name": "a.pdf"})[0] == 403  # no token
        auth = {"X-App-Token": token}
        status, _, body = _request(port, "POST", "/api/upload", pdf, {**auth, "X-File-Name": quote("책 하나.pdf")})
        book_id = json.loads(body)["id"]
        assert status == 200
        status, _, body = _request(port, "POST", f"/api/books/{book_id}/convert", b'{"profile": "compact"}', auth)
        assert status == 202 and json.loads(body)["options"]["profile"] == "compact"
        lib.wait()
        state = json.loads(_request(port, "GET", "/api/state")[2])
        assert state["books"][0]["state"] == "done"
        status, headers, epub = _request(port, "GET", f"/api/books/{book_id}/epub")
        assert status == 200 and epub[:2] == b"PK" and "filename*=UTF-8''" + quote("책 하나.epub") in headers["Content-Disposition"]
        assert _request(port, "GET", "/api/books/0123456789abcdef/epub")[0] == 404
        status, _, body = _request(port, "POST", f"/api/books/{book_id}/review", b"{}", auth)
        assert status == 200 and json.loads(body)["url"].startswith("http://127.0.0.1:")
    finally:
        server.shutdown()
        server.server_close()


def test_converting_a_book_again_keeps_its_corrections(synthetic_dir, tmp_path):
    """'Convert again' applies the corrections made in the review page (ADR-076): it
    used to give the engine's text back while the corrections file stayed on disk. One
    whose block is no longer the same is counted as held, and the rest apply."""
    import json

    from pubify.review.server import ReviewApp

    lib = Library(tmp_path / "lib", tables="native", convert_opts={"epubcheck": False})
    pdf = synthetic_dir / "text_mixed.pdf"
    with pdf.open("rb") as fh:
        book_id = lib.add("text_mixed.pdf", fh, pdf.stat().st_size)
    lib.enqueue(book_id)
    lib.wait()
    out = lib.root / book_id / "out"
    app = ReviewApp(out, lib.pdf(book_id), cache_dir=lib.cache, convert_opts={"epubcheck": False})
    paras = [b for b in app.book()["blocks"] if b["kind"] == "paragraph" and b["editable"]]
    app.add_override({"action": "replace_text", "block_id": paras[0]["id"], "text": "고친 문장."})
    doc = json.loads(app.overrides_path.read_text(encoding="utf-8"))
    doc["overrides"].append({"id": "ov-stale", "action": "replace_text", "block_id": paras[1]["id"], "text": "엉뚱한 글.", "reason": "r",
                             "author": "t", "target": {"kind": "paragraph", "sha256": "0" * 64}})
    app.overrides_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    lib.enqueue(book_id, profile="compact")
    lib.wait()
    book = next(b for b in lib.books() if b["id"] == book_id)
    assert (book["state"], book["corrections"], book["corrections_held"]) == ("done", 1, 1)
    text = {b["id"]: b["content"].get("text") for b in json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]["blocks"]}
    assert text[paras[0]["id"]] == "고친 문장." and text[paras[1]["id"]] == paras[1]["text"]


def _reviewed_library(synthetic_dir, tmp_path, monkeypatch, reviewer):
    """A library with one converted book; the bundle step is skipped and ``reviewer``
    stands in for the model (it gets the corrections path and the book's blocks)."""
    import json

    from pubify import externals
    from pubify.review import model

    lib = Library(tmp_path / "lib", tables="native", convert_opts={"epubcheck": False})
    pdf = synthetic_dir / "text_mixed.pdf"
    with pdf.open("rb") as fh:
        book_id = lib.add("text_mixed.pdf", fh, pdf.stat().st_size)
    lib.enqueue(book_id)
    lib.wait()
    out = lib.root / book_id / "out"
    blocks = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]["blocks"]
    monkeypatch.setattr(externals, "claude", lambda: Path("claude"))
    monkeypatch.setattr(model, "bundle", lambda book, pdf, out, auto=12, **_: (out.mkdir(parents=True), {"pages": [0], "out": str(out)})[1])
    monkeypatch.setattr(model, "run_reviewer", lambda work, bundle_dir, corrections, **_: reviewer(corrections, blocks))
    return lib, book_id, out, blocks


def test_a_model_review_started_in_the_app_corrects_the_book_in_place(synthetic_dir, tmp_path, monkeypatch):
    """ADR-084: the corrections join the book's own corrections file, the book is rebuilt
    where it is, and the card tells what the review did."""
    import json

    def reviewer(corrections, blocks):
        para = next(b for b in blocks if b["kind"] == "paragraph")
        corrections.write_text(json.dumps({"reviewer": "test-model", "corrections": [
            {"action": "set_kind", "block_id": para["id"], "kind": "heading", "reason": "a title in the source"}],
            "unresolved": [{"page_index": 0, "problem": "a figure label is small"}]}), encoding="utf-8")

    lib, book_id, out, blocks = _reviewed_library(synthetic_dir, tmp_path, monkeypatch, reviewer)
    job = lib.enqueue_model_review(book_id, pages=6)
    assert (job["state"], job["kind"]) == ("queued", "review")
    lib.wait()
    book = next(b for b in lib.books() if b["id"] == book_id)
    assert book["state"] == "done" and "model_review_error" not in book
    assert book["model_review"] == {"accepted": 1, "rejected": 0, "unresolved": 1, "withdrawn": 0, "pages": 3, "rechecked": 1}
    assert book["corrections"] == 1
    para = next(b for b in blocks if b["kind"] == "paragraph")
    now = {b["id"]: b["kind"] for b in json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]["blocks"]}
    assert now[para["id"]] == "heading"
    saved = json.loads((lib.root / book_id / "out.overrides.json").read_text(encoding="utf-8"))["overrides"]
    assert [(o["action"], o["author"]) for o in saved] == [("set_kind", "test-model")]
    lib.enqueue(book_id)  # 'convert again' keeps the correction and the review's report
    lib.wait()
    book = next(b for b in lib.books() if b["id"] == book_id)
    assert book["corrections"] == 1 and book["model_review"]["unresolved"] == 1


def test_a_model_review_that_stops_leaves_the_book_as_it_was(synthetic_dir, tmp_path, monkeypatch):
    import pytest

    from pubify.app.server import AppError
    from pubify.review import model

    def reviewer(corrections, blocks):
        raise model.ModelReviewError("the reviewer stopped with an error: not logged in")

    lib, book_id, out, _ = _reviewed_library(synthetic_dir, tmp_path, monkeypatch, reviewer)
    epub_before = lib.epub(book_id)[0].read_bytes()
    lib.enqueue_model_review(book_id)
    lib.wait()
    book = next(b for b in lib.books() if b["id"] == book_id)
    assert book["state"] == "done" and "not logged in" in book["model_review_error"] and book["model_review"] is None
    assert lib.epub(book_id)[0].read_bytes() == epub_before and not (lib.root / book_id / "out.overrides.json").exists()
    with pytest.raises(AppError):
        lib.enqueue_model_review(book_id, pages=80)
    lib.enqueue(book_id)  # a new conversion clears the note
    lib.wait()
    assert "model_review_error" not in next(b for b in lib.books() if b["id"] == book_id)


def test_the_library_reads_scanned_pages_when_asked(tmp_path, monkeypatch):
    import io

    from tests.test_ocr import TEXT, _fake_reader, _scan

    _fake_reader(monkeypatch, TEXT)
    lib = _lib(tmp_path)
    assert lib.state()["ocr"] == {"available": True, "languages": ["ko", "ja", "en"]}  # the page shows the choice
    data = _scan(tmp_path / "scan.pdf").read_bytes()
    book_id = lib.add("스캔.pdf", io.BytesIO(data), len(data))
    with pytest.raises(AppError):
        lib.enqueue(book_id, ocr="xx")
    assert lib.enqueue(book_id, ocr="ko")["options"]["ocr"] == "ko"
    lib.wait()
    assert lib.books()[0]["state"] == "done"
    qa = json.loads(next(lib.root.rglob("qa-report.json")).read_text(encoding="utf-8"))
    assert qa["ocr"]["language"] == "ko" and len(qa["ocr"]["pages"]) == 1
    lib.enqueue(book_id)  # converted again without it: pictures
    lib.wait()
    assert json.loads(next(lib.root.rglob("qa-report.json")).read_text(encoding="utf-8")).get("ocr") is None


def test_the_page_hides_the_ocr_choice_until_the_reader_is_there():
    from pubify.app.page import PAGE_HTML

    assert '<label id="ocr-opt" hidden' in PAGE_HTML and 'state.ocr && state.ocr.available' in PAGE_HTML


def test_a_review_of_named_pages_runs_in_batches_and_takes_back_a_wrong_correction(synthetic_dir, tmp_path, monkeypatch):
    """ADR-089: the pages the user names, a bundle and a reviewer per batch, and a second
    look at the corrected pages that withdraws the correction it calls wrong."""
    import json

    from pubify.review import model

    lib, book_id, out, blocks = _reviewed_library(synthetic_dir, tmp_path, monkeypatch, None)
    paras = [next(b for b in blocks if b["kind"] == "paragraph" and b["id"].startswith(f"p{n}-")) for n in (0, 2)]
    bundles, phases = [], []

    def bundle(book, pdf, bdir, pages=None, **_):
        bundles.append((bdir.name, pages))
        bdir.mkdir(parents=True)
        return {"pages": pages, "out": str(bdir)}

    def run(work, bundle_dir, result, prompt=None, key="corrections", **_):
        if prompt is None:  # the reviewer: one correction per batch, for the page of the batch
            page = bundles[[n for n, _ in bundles].index(bundle_dir.name)][1][0]
            mine = [{"action": "set_kind", "block_id": p["id"], "kind": "heading", "reason": "a title"} for p in paras if p["id"].startswith(f"p{page}-")]
            result.write_text(json.dumps({"reviewer": "test-model", "corrections": mine, "unresolved": [{"page_index": page, "problem": "x"}]}), encoding="utf-8")
        else:  # the second look: the first correction made the book differ from the source
            assert "applied.json" in prompt and str(bundle_dir) in prompt and key == "wrong"
            applied = json.loads((work / "applied.json").read_text(encoding="utf-8"))
            assert [a["pages"] for a in applied] == [[0], [2]]
            result.write_text(json.dumps({"checker": "test-model", "wrong": [{"id": applied[0]["id"], "reason": "a sentence, not a title"}]}), encoding="utf-8")

    monkeypatch.setattr(model, "bundle", bundle)
    monkeypatch.setattr(model, "run_reviewer", run)
    monkeypatch.setattr(model, "BATCH", 1)
    with pytest.raises(AppError):
        lib.enqueue_model_review(book_id, page_list="2-1")
    with pytest.raises(AppError):
        lib.enqueue_model_review(book_id, page_list="1-100")  # more than one review takes
    lib.enqueue_model_review(book_id, page_list="1, 3")
    lib.wait()
    book = next(b for b in lib.books() if b["id"] == book_id)
    assert "model_review_error" not in book, book.get("model_review_error")
    assert [(n, p) for n, p in bundles] == [("bundle-1", [0]), ("bundle-2", [2]), ("recheck-1", [0]), ("recheck-2", [2])]
    assert book["model_review"] == {"accepted": 1, "rejected": 0, "unresolved": 2, "withdrawn": 1, "pages": 2, "rechecked": 2}
    now = {b["id"]: b["kind"] for b in json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]["blocks"]}
    assert now[paras[0]["id"]] == "paragraph" and now[paras[1]["id"]] == "heading"
    saved = json.loads((lib.root / book_id / "out.overrides.json").read_text(encoding="utf-8"))["overrides"]
    assert [o["id"] for o in saved] == ["m-2"]
    report = json.loads((out / "model-review.json").read_text(encoding="utf-8"))
    assert report["withdrawn"][0]["withdrawn"] == "a sentence, not a title" and report["pages"] == [0, 2]
    lib.enqueue_model_review(book_id, page_list="9")  # not a page of this three-page book
    lib.wait()
    assert "not pages of this book: 9" in next(b for b in lib.books() if b["id"] == book_id)["model_review_error"]


def test_a_second_look_that_stops_keeps_the_corrections(synthetic_dir, tmp_path, monkeypatch):
    import json

    from pubify.review import model

    lib, book_id, out, blocks = _reviewed_library(synthetic_dir, tmp_path, monkeypatch, None)
    para = next(b for b in blocks if b["kind"] == "paragraph")

    def run(work, bundle_dir, result, prompt=None, **_):
        if prompt is not None:
            raise model.ModelReviewError("the reviewer did not finish in 30 minutes")
        result.write_text(json.dumps({"corrections": [{"action": "set_kind", "block_id": para["id"], "kind": "heading", "reason": "t"}]}), encoding="utf-8")

    monkeypatch.setattr(model, "run_reviewer", run)
    lib.enqueue_model_review(book_id)
    lib.wait()
    book = next(b for b in lib.books() if b["id"] == book_id)
    assert "model_review_error" not in book and book["model_review"]["accepted"] == 1 and book["corrections"] == 1
    assert "did not finish" in json.loads((out / "model-review.json").read_text(encoding="utf-8"))["recheck_error"]


def test_a_job_that_waits_is_taken_off_the_queue_and_a_running_conversion_is_not_stopped(synthetic_dir, tmp_path, monkeypatch):
    # ADR-092
    import threading

    from pubify import convert as convert_module

    lib = _lib(tmp_path)
    ids = []
    for name in ("text_mixed.pdf", "mixed.pdf"):
        pdf = synthetic_dir / name
        with pdf.open("rb") as fh:
            ids.append(lib.add(pdf.name, fh, pdf.stat().st_size))
    started, go, real = threading.Event(), threading.Event(), convert_module.convert

    def slow(*a, **kw):
        started.set()
        assert go.wait(60)
        return real(*a, **kw)

    monkeypatch.setattr(convert_module, "convert", slow)
    with pytest.raises(AppError):
        lib.cancel(ids[0])  # nothing waits or runs
    lib.enqueue(ids[0])
    assert started.wait(60)
    lib.enqueue(ids[1])
    state = {b["id"]: b["state"] for b in lib.books()}
    assert (state[ids[0]], state[ids[1]]) == ("running", "queued")
    assert lib.cancel(ids[1]) == {"cancelled": "queued"}
    with pytest.raises(AppError, match="cannot be stopped"):
        lib.cancel(ids[0])
    go.set()
    lib.wait()
    state = {b["id"]: b["state"] for b in lib.books()}
    assert (state[ids[0]], state[ids[1]]) == ("done", "new")


def test_a_model_review_that_is_cancelled_leaves_the_book_as_it_was(synthetic_dir, tmp_path, monkeypatch):
    # ADR-092: the models are ended and the corrections file is what it was
    import threading

    from pubify.review import model

    lib, book_id, out, blocks = _reviewed_library(synthetic_dir, tmp_path, monkeypatch, None)
    before = (out / "content.json").read_bytes()
    waiting = threading.Event()

    def run(work, bundle_dir, result, cancel=None, **_):
        waiting.set()
        assert cancel.wait(60)  # what run_reviewer does: wait on the model, hear of the cancel
        raise model.ReviewCancelled("the review was cancelled")

    monkeypatch.setattr(model, "run_reviewer", run)
    lib.enqueue_model_review(book_id)
    assert waiting.wait(60)
    assert lib.cancel(book_id) == {"cancelled": "running"}
    lib.wait()
    book = next(b for b in lib.books() if b["id"] == book_id)
    assert book["state"] == "done" and book["model_review_error"] == "cancelled" and book["model_review"] is None
    assert (out / "content.json").read_bytes() == before and not (lib.root / book_id / "out.overrides.json").exists()
    assert not lib.cancels


def test_a_review_that_waits_for_the_one_before_it_has_not_begun(synthetic_dir, tmp_path, monkeypatch):
    """One review runs at a time. The second one waits: it is shown as waiting (no clock,
    nothing to stop) and cancelling it takes it off at once, though a worker holds it."""
    import threading
    import time

    from pubify import externals
    from pubify.review import model

    lib = Library(tmp_path / "lib", tables="native", convert_opts={"epubcheck": False}, workers=2)
    ids = []
    for name in ("text_mixed.pdf", "mixed.pdf"):
        with (synthetic_dir / name).open("rb") as fh:
            ids.append(lib.add(name, fh, (synthetic_dir / name).stat().st_size))
        lib.enqueue(ids[-1])
    lib.wait()
    first, second = ids
    began, go, ran = threading.Event(), threading.Event(), []

    def review_book(out, pdf, work, **_):
        ran.append(out.parent.name)
        began.set()
        assert go.wait(60)

    monkeypatch.setattr(externals, "claude", lambda: Path("claude"))
    monkeypatch.setattr(model, "review_book", review_book)
    lib.enqueue_model_review(first)
    assert began.wait(60)
    lib.enqueue_model_review(second)
    time.sleep(0.5)  # the free worker has taken the second review by now, and waits with it
    book = next(b for b in lib.books() if b["id"] == second)
    assert book["state"] == "queued" and book["kind"] == "review" and "started" not in book and second not in lib.cancels
    assert lib.cancel(second) == {"cancelled": "queued"}
    assert next(b for b in lib.books() if b["id"] == second)["state"] == "done"  # at once, the first still runs
    assert next(b for b in lib.books() if b["id"] == first)["state"] == "running"
    lib.enqueue_model_review(second)  # asked again while the first still runs: it waits again, and runs in its turn
    go.set()
    lib.wait()
    assert ran == [first, second] and not lib.cancels
    assert all(b["state"] == "done" for b in lib.books())


def test_cancelling_during_the_second_look_keeps_the_corrections(synthetic_dir, tmp_path, monkeypatch):
    import json

    from pubify.review import model

    lib, book_id, out, blocks = _reviewed_library(synthetic_dir, tmp_path, monkeypatch, None)
    para = next(b for b in blocks if b["kind"] == "paragraph")

    def run(work, bundle_dir, result, prompt=None, cancel=None, **_):
        if prompt is not None:
            lib.cancel(book_id)
            assert cancel.is_set()
            raise model.ReviewCancelled("the review was cancelled")
        result.write_text(json.dumps({"corrections": [{"action": "set_kind", "block_id": para["id"], "kind": "heading", "reason": "t"}]}), encoding="utf-8")

    monkeypatch.setattr(model, "run_reviewer", run)
    lib.enqueue_model_review(book_id)
    lib.wait()
    book = next(b for b in lib.books() if b["id"] == book_id)
    assert "model_review_error" not in book and book["model_review"]["accepted"] == 1 and book["corrections"] == 1
    assert "cancelled" in book["model_review_unchecked"]


def test_pages_are_named_as_a_pdf_viewer_counts_them():
    from pubify.review import model

    assert model.parse_pages("33, 365-367,33") == [32, 364, 365, 366]
    for bad in ("", "0", "5-3", "a", "3-"):
        with pytest.raises(model.ModelReviewError):
            model.parse_pages(bad)


def test_a_book_is_taken_out_of_the_library_with_all_that_was_made_of_it(synthetic_dir, tmp_path, monkeypatch):
    """Removing a book deletes its folder (ADR-126): not while it is being worked on,
    and the same PDF can be added again afterwards as a new book."""
    import threading

    from pubify import convert as convert_module
    from pubify.app.server import REMOVED

    lib = _lib(tmp_path)
    pdf = synthetic_dir / "text_mixed.pdf"
    with pdf.open("rb") as fh:
        book_id = lib.add(pdf.name, fh, pdf.stat().st_size)
    started, go, real = threading.Event(), threading.Event(), convert_module.convert

    def slow(*a, **kw):
        started.set()
        assert go.wait(60)
        return real(*a, **kw)

    monkeypatch.setattr(convert_module, "convert", slow)
    lib.enqueue(book_id)
    assert started.wait(60)
    with pytest.raises(AppError, match="being worked on"):
        lib.remove(book_id)
    go.set()
    lib.wait()
    assert lib.books()[0]["state"] == "done" and lib.source_page(book_id, 0)
    server, token = make_server(lib)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        assert _request(port, "POST", f"/api/books/{book_id}/remove")[0] == 403  # no token
        status, _, body = _request(port, "POST", f"/api/books/{book_id}/remove", body=b"{}", headers={"X-App-Token": token})
        assert status == 200 and json.loads(body) == {"removed": book_id, "left": None}
        status, _, body = _request(port, "POST", f"/api/books/{book_id}/remove", body=b"{}", headers={"X-App-Token": token})
        assert status == 400 and "no such book" in json.loads(body)["error"]
    finally:
        server.shutdown()
        server.server_close()
    assert lib.books() == [] and not (lib.root / book_id).exists() and not lib.sources
    assert not [p for p in lib.root.iterdir() if p.name.startswith(REMOVED)]
    with pdf.open("rb") as fh:
        assert lib.add(pdf.name, fh, pdf.stat().st_size) == book_id
    assert lib.books()[0]["state"] == "new"


def test_what_a_removal_left_behind_is_not_a_book_and_goes_when_the_app_starts(tmp_path):
    from pubify.app.server import REMOVED

    root = tmp_path / "lib"
    left = root / f"{REMOVED}0123456789abcdef-aaaa"
    left.mkdir(parents=True)
    (left / "book.json").write_text('{"name": "x.pdf", "file": "x.pdf", "added": 1}', encoding="utf-8")
    lib = Library(root, tables="native")
    assert lib.books() == [] and not left.exists()


def test_the_page_offers_to_remove_a_book_and_says_what_goes():
    from pubify.app.page import PAGE_HTML

    assert "/remove`" in PAGE_HTML and "되돌릴 수 없습니다" in PAGE_HTML
