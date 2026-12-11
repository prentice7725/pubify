"""What the phone viewer needs from an EPUB (ADR-106): its documents in reading order,
its contents, where each source page is, and the files themselves.

Everything is read from the EPUB (a zip) as it is: the viewer shows the file a reader
would get, not the converter's intermediate data. No name from a request reaches the
file system: a member is looked up among the names the zip lists.
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

TYPES = {".xhtml": "application/xhtml+xml", ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".svg": "image/svg+xml",
         ".webp": "image/webp", ".ncx": "application/xml", ".opf": "application/xml", ".xml": "application/xml",
         ".otf": "font/otf", ".ttf": "font/ttf", ".woff": "font/woff", ".woff2": "font/woff2"}
_SOURCE_PAGE = re.compile(rb'data-source-page="(\d+)"')


class ReadingError(ValueError):
    pass


def member(epub: Path, name: str) -> tuple[bytes, str]:
    """A file of the EPUB and its media type."""
    with zipfile.ZipFile(epub) as z:
        if name not in z.namelist():
            raise ReadingError("no such file in this EPUB")
        return z.read(name), TYPES.get(posixpath.splitext(name)[1].lower(), "application/octet-stream")


def _toc(nav: ET.Element, base: str) -> list[dict]:
    out: list[dict] = []

    def walk(ol: ET.Element, level: int) -> None:
        for li in ol.findall("./{*}li"):
            a = li.find("./{*}a")
            if a is not None and a.attrib.get("href"):
                href, _, frag = a.attrib["href"].partition("#")
                out.append({"level": level, "title": "".join(a.itertext()).strip(),
                            "href": posixpath.normpath(posixpath.join(base, unquote(href))), "id": frag})
            for sub in li.findall("./{*}ol"):
                walk(sub, level + 1)

    for n in nav.findall(".//{*}nav"):
        if n.attrib.get("{http://www.idpf.org/2007/ops}type") == "toc":
            for ol in n.findall("./{*}ol"):
                walk(ol, 0)
    return out


def manifest(epub: Path) -> dict:
    """``spine`` (member names in reading order), ``toc`` (level, title, href, id) and
    ``pages`` (source page index -> index of the first spine document that holds it)."""
    try:
        with zipfile.ZipFile(epub) as z:
            names = set(z.namelist())
            opf_name = ET.fromstring(z.read("META-INF/container.xml")).find(".//{*}rootfile").attrib["full-path"]
            base = posixpath.dirname(opf_name)
            package = ET.fromstring(z.read(opf_name))
            items = {i.attrib["id"]: i.attrib for i in package.findall("./{*}manifest/{*}item")}
            resolve = lambda href: posixpath.normpath(posixpath.join(base, unquote(href)))  # noqa: E731
            spine = [resolve(items[r.attrib["idref"]]["href"]) for r in package.findall("./{*}spine/{*}itemref") if r.attrib.get("idref") in items]
            spine = [s for s in spine if s in names]
            nav = next((resolve(i["href"]) for i in items.values() if "nav" in i.get("properties", "").split()), None)
            toc = _toc(ET.fromstring(z.read(nav)), posixpath.dirname(nav)) if nav in names else []
            pages: dict[int, int] = {}
            for k, name in enumerate(spine):
                for m in _SOURCE_PAGE.finditer(z.read(name)):
                    pages.setdefault(int(m.group(1)), k)
            title = package.findtext(".//{http://purl.org/dc/elements/1.1/}title") or ""
    except (KeyError, AttributeError, ET.ParseError, zipfile.BadZipFile) as exc:
        raise ReadingError(f"this EPUB cannot be read: {exc}") from None
    return {"title": title, "spine": spine, "toc": toc, "pages": {str(k): v for k, v in sorted(pages.items())}}
