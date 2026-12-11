"""The phone viewer (ADR-106): the EPUB's documents, contents and source pages, served
from the EPUB itself, with no script allowed in the book."""
from __future__ import annotations

import io
import json
import re
import threading
from pathlib import Path

import pytest

from pubify.app import reading, viewer
from pubify.app.server import Library, make_server
from tests.test_app import _request


@pytest.fixture()
def book(synthetic_dir, tmp_path):
    lib = Library(tmp_path / "lib", tables="native", convert_opts={"epubcheck": False})
    data = (synthetic_dir / "text_mixed.pdf").read_bytes()
    book_id = lib.add("내 책.pdf", io.BytesIO(data), len(data))
    lib.enqueue(book_id)
    lib.wait()
    return lib, book_id


def test_the_manifest_lists_documents_contents_and_source_pages(book):
    lib, book_id = book
    m = reading.manifest(lib.epub(book_id)[0])
    assert m["spine"] and all(name.endswith(".xhtml") for name in m["spine"])
    assert all(0 <= doc < len(m["spine"]) for doc in m["pages"].values()) and "0" in m["pages"]
    assert all(t["href"] in m["spine"] and t["title"] for t in m["toc"])
    body, ctype = reading.member(lib.epub(book_id)[0], m["spine"][0])
    assert ctype == "application/xhtml+xml" and b"data-source-page" in body
    for name in ("../book.json", "EPUB/../../book.json", "/etc/passwd", "nothing.xhtml"):
        with pytest.raises(reading.ReadingError):
            reading.member(lib.epub(book_id)[0], name)


def test_the_server_shows_the_book_and_lets_no_script_run_in_it(book):
    lib, book_id = book
    server, _token = make_server(lib)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        status, _, page = _request(port, "GET", f"/read/{book_id}")
        assert status == 200 and book_id.encode() in page and "내 책".encode() in page and b"__ID__" not in page
        status, _, body = _request(port, "GET", f"/api/books/{book_id}/reading")
        spine = json.loads(body)["spine"]
        assert status == 200 and spine
        c = __import__("http.client").client.HTTPConnection("127.0.0.1", port, timeout=60)
        c.request("GET", f"/book/{book_id}/{spine[0]}", headers={"Host": f"127.0.0.1:{port}"})
        r = c.getresponse()
        r.read()
        assert r.status == 200 and r.getheader("Content-Type") == "application/xhtml+xml"
        assert any("script-src 'none'" in v for k, v in r.getheaders() if k == "Content-Security-Policy")
        c.close()
        assert _request(port, "GET", f"/book/{book_id}/..%2F..%2Fbook.json")[0] == 404
        assert _request(port, "GET", "/read/0123456789abcdef")[0] == 404
        assert _request(port, "GET", f"/read/{book_id}", host="evil.example:80")[0] == 403
    finally:
        server.shutdown()
        server.server_close()


def test_the_viewer_opens_at_the_width_the_model_review_looks_at():
    shots = (Path(reading.__file__).parents[1] / "review" / "epub_shots.py").read_text(encoding="utf-8")
    assert int(re.search(r"^WIDTH = (\d+)", shots, re.M).group(1)) == viewer.WIDTH
    assert f'device: "{viewer.WIDTH}x' in viewer.VIEWER_HTML


def test_the_cover_has_its_page_to_itself():
    from pubify.app.viewer import VIEWER_HTML
    from pubify.publish import profile

    assert "figure.cover { break-after: column !important; }" in VIEWER_HTML  # pages are columns in the viewer
    assert "figure.cover { break-after: page; page-break-after: always; }" in profile.css()


def test_a_callout_is_shown_at_the_end_of_its_code_line_and_is_not_code():
    import re

    from pubify.publish import profile
    from pubify.publish.xhtml import code_lines_html

    html = code_lines_html("a = 1\n  b = 2\nc = 3", None, {0: "❶", 2: "❷❸"})
    assert re.findall(r'<span class="cl i(\d)"( data-co="[^"]+")?>', html) == [("0", ' data-co="❶"'), ("2", ""), ("0", ' data-co="❷❸"')]
    assert re.sub(r"<[^>]+>", "", html) == "a = 1\n  b = 2\nc = 3"  # the text of the element is the code alone
    assert "pre.code span.cl[data-co]::after { content: attr(data-co); position: absolute; right: 0;" in profile.css()
    assert "ol.callouts" not in profile.css()


def test_the_last_page_of_a_document_can_be_scrolled_to_in_full():
    from pubify.app.viewer import VIEWER_HTML

    assert "d.documentElement.style.minWidth = `${pages * w}px`;" in VIEWER_HTML
