"""EPUB 3 writers: the direct writer (default, ADR-016) and Pandoc (comparison).

Both take the same rendered spine documents.

* direct: we write mimetype/container/OPF/nav ourselves; block ids,
  ``doc-pagebreak`` markers, a hierarchical toc and a ``page-list`` nav survive
  exactly; zip timestamps are fixed so the same input gives the same bytes.
  The package also carries dc:creator, a cover image (EPUB 3 ``cover-image``
  plus the EPUB 2 ``meta name="cover"``) and an NCX: some readers refuse a
  book without them ("missing metadata", F-19).
* pandoc: the documents concatenated into one HTML through
  ``pandoc -f html -t epub3``; Pandoc rebuilds the package (ids may change).
"""
from __future__ import annotations

import hashlib
import html
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from techbook.publish.xhtml import CSS, Rendered, document

FIXED_ZIP_TIME = (2020, 1, 1, 0, 0, 0)


@dataclass
class SpineDoc:
    name: str  # file name inside EPUB/, e.g. "ch001.xhtml"
    title: str
    rendered: Rendered


def _esc(s: str) -> str:
    return html.escape(s, quote=True)


def identifier(source_sha256: str, pages: list[int]) -> str:
    """Stable urn:uuid derived from the source hash and page selection."""
    h = hashlib.sha256((source_sha256 + ":" + ",".join(map(str, pages))).encode()).hexdigest()
    return f"urn:uuid:{h[:8]}-{h[8:12]}-5{h[13:16]}-a{h[17:20]}-{h[20:32]}"


def _nested_ol(entries: list[tuple[int, str, str]]) -> str:
    """entries: (level, text, href) in reading order -> nested <ol> (EPUB nav rules)."""
    if not entries:
        return ""
    out, depth = [], -1
    for level, text, href in entries:
        level = max(0, min(level, depth + 1))  # never skip a level
        if level > depth:
            out.append("<ol>")
        else:
            out.append("</li>")
            while depth > level:
                out.append("</ol></li>")
                depth -= 1
        out.append(f'<li><a href="{_esc(href)}">{_esc(text) or "&#8203;"}</a>')
        depth = level
    out.append("</li>")
    while depth > 0:
        out.append("</ol></li>")
        depth -= 1
    out.append("</ol>")
    return "".join(out)


def _nav(title: str, lang: str, toc: list[tuple[int, str, str]], page_list: list[tuple[str, str]], first_doc: str) -> str:
    toc = toc or [(0, title, first_doc)]
    body = f'<nav epub:type="toc" id="toc"><h1>{_esc(title)}</h1>{_nested_ol(toc)}</nav>'
    if page_list:
        items = "".join(f'<li><a href="{_esc(href)}">{_esc(label)}</a></li>' for label, href in page_list)
        body += f'<nav epub:type="page-list" id="page-list" hidden=""><h1>Pages</h1><ol>{items}</ol></nav>'
    return document(title, lang, body)


def _ncx(title: str, ident: str, toc: list[tuple[int, str, str]], first_doc: str) -> str:
    """EPUB 2 navigation for older readers (flat entries with nesting by level)."""
    toc = toc or [(0, title, first_doc)]
    out, stack, n = [], [], 0
    orders: dict[str, int] = {}
    for level, text, href in toc:
        level = max(0, min(level, len(stack)))
        while len(stack) > level:
            out.append("</navPoint>")
            stack.pop()
        n += 1
        order = orders.setdefault(href, len(orders) + 1)  # same target -> same playOrder (NCX rule)
        out.append(f'<navPoint id="np{n}" playOrder="{order}"><navLabel><text>{_esc(text) or "-"}</text></navLabel><content src="{_esc(href)}"/>')
        stack.append(n)
    out += ["</navPoint>"] * len(stack)
    depth = max((lv for lv, _, _ in toc), default=0) + 1
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            f'<head><meta name="dtb:uid" content="{_esc(ident)}"/><meta name="dtb:depth" content="{depth}"/>'
            '<meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head>'
            f'<docTitle><text>{_esc(title)}</text></docTitle><navMap>{"".join(out)}</navMap></ncx>\n')


def _opf(title: str, lang: str, ident: str, docs: list[SpineDoc], assets: list[tuple[str, str]], modified: str,
         creators: list[str], cover: str | None) -> str:
    items = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
             '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
             '<item id="css" href="style.css" media-type="text/css"/>']
    if cover:
        items.append(f'<item id="cover-image" href="{_esc(cover)}" media-type="{"image/png" if cover.endswith(".png") else "image/jpeg"}" properties="cover-image"/>')
    items += [f'<item id="d{n}" href="{_esc(d.name)}" media-type="application/xhtml+xml"/>' for n, d in enumerate(docs)]
    items += [f'<item id="a{n}" href="{_esc(a)}" media-type="{mt}"/>' for n, (a, mt) in enumerate(assets)]
    spine = "".join(f'<itemref idref="d{n}"/>' for n in range(len(docs)))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id" xml:lang="{_esc(lang)}">\n'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'<dc:identifier id="pub-id">{_esc(ident)}</dc:identifier>\n<dc:title>{_esc(title)}</dc:title>\n<dc:language>{_esc(lang)}</dc:language>\n'
        + "".join(f"<dc:creator>{_esc(c)}</dc:creator>\n" for c in creators)
        + ('<meta name="cover" content="cover-image"/>\n' if cover else "")
        + f'<meta property="dcterms:modified">{modified}</meta>\n</metadata>\n'
        "<manifest>\n" + "\n".join(items) + "\n</manifest>\n"
        f'<spine toc="ncx">{spine}</spine>\n</package>\n'
    )


def _zip_write(z: zipfile.ZipFile, name: str, data: bytes | str, compress: bool = True) -> None:
    info = zipfile.ZipInfo(name, date_time=FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    z.writestr(info, data.encode("utf-8") if isinstance(data, str) else data)


def write_direct(out: Path, docs: list[SpineDoc], toc: list[tuple[int, str, str]], title: str, lang: str, ident: str,
                 modified: str | None = None, creators: list[str] | None = None, cover: bytes | None = None,
                 css: str | None = None) -> None:
    """``toc`` hrefs are relative to EPUB/ (e.g. "ch002.xhtml#p40-b0001").

    ``cover`` is JPEG (or PNG) bytes of the cover image; ``creators`` default to
    "Unknown" because some readers reject a book without dc:creator.
    """
    creators = [c for c in (creators or []) if c.strip()] or ["Unknown"]
    cover_name = None if cover is None else ("cover.png" if cover[1:4] == b"PNG" else "cover.jpg")
    modified = modified or "2020-01-01T00:00:00Z"
    page_list = [(label, f"{d.name}#{pid}") for d in docs for pid, label in d.rendered.pagebreaks]
    assets: dict[str, tuple[bytes, str]] = {}
    for d in docs:
        for a in d.rendered.assets:
            assets[a.name] = (a.data, a.media_type)
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w") as z:
        _zip_write(z, "mimetype", "application/epub+zip", compress=False)  # first and stored (OCF)
        _zip_write(z, "META-INF/container.xml",
                   '<?xml version="1.0" encoding="UTF-8"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="EPUB/package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>\n')
        _zip_write(z, "EPUB/package.opf", _opf(title, lang, ident, docs, [(n, assets[n][1]) for n in sorted(assets)], modified, creators, cover_name))
        _zip_write(z, "EPUB/nav.xhtml", _nav(title, lang, toc, page_list, docs[0].name if docs else "nav.xhtml"))
        _zip_write(z, "EPUB/toc.ncx", _ncx(title, ident, toc, docs[0].name if docs else "nav.xhtml"))
        if cover_name:
            _zip_write(z, f"EPUB/{cover_name}", cover, compress=False)
        _zip_write(z, "EPUB/style.css", css if css is not None else CSS)
        for d in docs:
            _zip_write(z, f"EPUB/{d.name}", document(d.title or title, lang, d.rendered.body))
        for name in sorted(assets):
            _zip_write(z, f"EPUB/{name}", assets[name][0], compress=False)
    tmp.replace(out)


def write_pandoc(out: Path, docs: list[SpineDoc], title: str, lang: str, pandoc: Path, timeout: float = 600,
                 css: str | None = None) -> dict:
    """Return {"returncode", "stderr"}; failures are recorded by the caller."""
    if pandoc is None or not Path(pandoc).is_file():
        return {"returncode": 127, "stderr": "pandoc not found: set TECHBOOK_PANDOC or put pandoc on the PATH"}
    out = out.resolve()  # pandoc runs in a temporary directory
    work = Path(tempfile.mkdtemp(prefix="techbook-pandoc-"))
    try:
        for d in docs:
            for a in d.rendered.assets:
                p = work / a.name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(a.data)
        (work / "style.css").write_text(css if css is not None else CSS, encoding="utf-8")
        body = "\n".join(d.rendered.body for d in docs)
        (work / "content.html").write_text(
            f'<!DOCTYPE html><html lang="{_esc(lang)}"><head><meta charset="UTF-8"/><title>{_esc(title)}</title></head><body>\n{body}\n</body></html>',
            encoding="utf-8")
        cmd = [str(pandoc), "content.html", "--from=html", "--to=epub3", "--css=style.css", "--toc", "--toc-depth=2",
               f"--metadata=title:{title}", f"--metadata=lang:{lang}", "--resource-path=.", "-o", str(out)]
        proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        return {"returncode": proc.returncode, "stderr": proc.stderr[-2000:]}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"returncode": None, "stderr": f"{type(exc).__name__}: {exc}"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def now_modified() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
