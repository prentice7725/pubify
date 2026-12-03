"""Common comparison view for every engine.

IR-producing engines (native, docling) and EPUB-only black boxes (daikeren,
pdf2epub-v2) are reduced to the same shape so the evaluator treats them alike:

    {"text": str, "flow": str, "code_blocks": [str], "tables": [[[str]]], "figures": int}

``text`` is everything a reader would get, in reading order. ``flow`` is the
same text with position markers (FIG where a figure appears, CODE<i>CODE where
code block i starts) so the evaluator can check that figures and code sit
between the right pieces of prose. Page-level
attribution is only possible for IR engines; EPUB engines are evaluated per run
unit (one split of one book).
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

_SKIP_TEXT_KINDS = {"page_artifact"}
FIG = ""
CODE = ""
_MARKERS = re.compile("|[0-9]+")


def code_marker(i: int) -> str:
    return f"{CODE}{i}{CODE}"


def strip_markers(flow: str) -> str:
    return _MARKERS.sub("", flow)


def view_from_ir(ir: dict, pages: set[int] | None = None) -> dict:
    text_parts, code, tables, figures = [], [], [], 0
    for b in ir["blocks"]:
        if pages is not None and b["source_spans"][0]["page_index"] not in pages:
            continue
        kind, c = b["kind"], b["content"]
        if kind == "code":
            text_parts.append(code_marker(len(code)) + c["logical_text"])
            code.append(c["logical_text"])
        elif kind == "table":
            grid: dict[int, dict[int, str]] = {}
            for cell in c["cells"]:
                grid.setdefault(cell["row"], {})[cell["col"]] = cell["text"]
            rows = [[grid[r].get(k, "") for k in range(max(grid[r]) + 1)] for r in sorted(grid)]
            tables.append(rows)
            text_parts.append("\n".join(" ".join(r) for r in rows))
        elif kind == "figure":
            figures += 1
            text_parts.append(FIG + (c.get("alt") or ""))
        elif kind not in _SKIP_TEXT_KINDS:
            text_parts.append(c.get("text", ""))
    flow = "\n".join(text_parts)
    return {"text": strip_markers(flow), "flow": flow, "code_blocks": code, "tables": tables, "figures": figures}


class _XhtmlView(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.code: list[str] = []
        self.tables: list[list[list[str]]] = []
        self.figures = 0
        self._pre_depth = 0
        self._pre_buf: list[str] = []
        self._table_stack: list[list[list[str]]] = []
        self._cell: list[str] | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "nav"):
            self._skip += 1
        elif tag == "pre":
            self._pre_depth += 1
            if self._pre_depth == 1:
                self._pre_buf = []
                self.text.append(code_marker(len(self.code)))
        elif tag == "table":
            self._table_stack.append([])
        elif tag == "tr" and self._table_stack:
            self._table_stack[-1].append([])
        elif tag in ("td", "th") and self._table_stack:
            self._cell = []
        elif tag in ("img", "svg", "image"):
            self.figures += 1
            self.text.append(FIG)
        elif tag in ("br",):
            (self._pre_buf if self._pre_depth else self.text).append("\n")
        elif tag in ("p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "tr"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "nav"):
            self._skip = max(0, self._skip - 1)
        elif tag == "pre" and self._pre_depth:
            self._pre_depth -= 1
            block = "".join(self._pre_buf)
            self.code.append(block if block.endswith("\n") else block + "\n")
            self.text.append("\n" + block + "\n")
        elif tag in ("td", "th") and self._cell is not None and self._table_stack:
            if not self._table_stack[-1]:
                self._table_stack[-1].append([])
            self._table_stack[-1][-1].append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "table" and self._table_stack:
            self.tables.append([r for r in self._table_stack.pop() if r])

    def handle_data(self, data):
        if self._skip:
            return
        if self._pre_depth:
            self._pre_buf.append(data)
            return
        if self._cell is not None:
            self._cell.append(data)
        self.text.append(data)


def _spine_paths(z: zipfile.ZipFile) -> list[str]:
    container = ET.fromstring(z.read("META-INF/container.xml"))
    ns = {"c": "urn:oasis:names:tc:opendocument:xmlns:container"}
    opf_path = container.find(".//c:rootfile", ns).attrib["full-path"]
    opf = ET.fromstring(z.read(opf_path))
    o = {"o": "http://www.idpf.org/2007/opf"}
    manifest = {i.attrib["id"]: i.attrib["href"] for i in opf.findall(".//o:manifest/o:item", o)}
    base = posixpath.dirname(opf_path)
    out = []
    for ref in opf.findall(".//o:spine/o:itemref", o):
        href = manifest.get(ref.attrib["idref"])
        if href:
            out.append(posixpath.normpath(posixpath.join(base, href)))
    return out


def view_from_epub(path) -> dict:
    with zipfile.ZipFile(path) as z:
        parser = _XhtmlView()
        for item in _spine_paths(z):
            try:
                parser.feed(z.read(item).decode("utf-8", errors="replace"))
            except KeyError:
                continue
        parser.close()
    flow = re.sub(r"\n{3,}", "\n\n", "".join(parser.text))
    return {"text": strip_markers(flow), "flow": flow, "code_blocks": parser.code, "tables": parser.tables, "figures": parser.figures}
