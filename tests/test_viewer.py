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


def test_the_viewer_shows_the_source_page_beside_the_screen(book):
    """ADR-121: the page of the PDF the text on the screen was read from, as a picture."""
    lib, book_id = book
    server, _token = make_server(lib)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        status, headers, body = _request(port, "GET", f"/api/books/{book_id}/source/0.jpg")
        assert status == 200 and headers["Content-Type"] == "image/jpeg" and body[:2] == b"\xff\xd8"
        assert lib.source_page(book_id, 0) is lib.source_page(book_id, 0)  # kept: not rendered again
        assert _request(port, "GET", f"/api/books/{book_id}/source/9999.jpg")[0] == 404  # no such page
        assert _request(port, "GET", f"/api/books/{book_id}/source/..%2Fbook.jpg")[0] == 404
        assert _request(port, "GET", "/api/books/0123456789abcdef/source/0.jpg")[0] == 404
        assert _request(port, "GET", f"/api/books/{book_id}/source/0.jpg", host="evil.example:80")[0] == 403
    finally:
        server.shutdown()
        server.server_close()
    html = viewer.VIEWER_HTML
    assert 'id="srcimg"' in html and "/source/${src.at}.jpg" in html and 'id="showsrc"' in html
    # a screen in the middle of a long block names no page: the page before it is shown
    assert "if (first === null && before !== null) first = last = before;" in html
    # of two pages on one screen the one that takes most of it is shown, counted by what is on the screen
    assert "for (const c of e.getClientRects())" in html and "if (area > most) { at = n; most = area; }" in html
    assert "src = {first, last, at, most: at};" in html and "at: first}" not in html
    # the bar keeps the room of the place it names: a longer one does not push the screen down
    assert re.search(r"#where \{[^}]*min-width:25em[^}]*white-space:nowrap", html) and "new ResizeObserver(fit).observe" in html
    from pubify.app.page import PAGE_HTML
    assert "원본과 나란히 보기" in PAGE_HTML and "블록 교정" in PAGE_HTML and "휴대폰 화면으로 보기" not in PAGE_HTML


def test_the_viewer_opens_at_the_width_the_model_review_looks_at():
    shots = (Path(reading.__file__).parents[1] / "review" / "epub_shots.py").read_text(encoding="utf-8")
    assert int(re.search(r"^WIDTH = (\d+)", shots, re.M).group(1)) == viewer.WIDTH
    assert f'device: "{viewer.WIDTH}x' in viewer.VIEWER_HTML


def test_the_cover_has_its_page_to_itself():
    from pubify.app.viewer import VIEWER_HTML
    from pubify.publish import profile

    assert "figure.cover { break-after: column !important; }" in VIEWER_HTML  # pages are columns in the viewer
    assert "figure.cover { break-after: page; page-break-after: always; }" in profile.css()
    # so has a leaf of the front matter (ADR-120)
    assert "div.leaf { break-before: column !important; break-after: column !important; }" in VIEWER_HTML
    # a printed table of contents has its pages to itself, its title with the entries (ADR-122, ADR-128)
    assert "div.toc-pages { break-before: column !important; break-after: column !important; }" in VIEWER_HTML
    assert "div.toc-pages { break-before: page; page-break-before: always; break-after: page; page-break-after: always; }" in profile.css()
    assert "ul.printed-toc { break-before" not in VIEWER_HTML + profile.css()  # the list alone left its title on the page before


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
