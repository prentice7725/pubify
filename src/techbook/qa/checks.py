"""Publishing checks (M0c REQ-03).

* :func:`run_epubcheck` - W3C EPUBCheck as the conformance gate (NFR-004).
* :func:`roundtrip` - did the EPUB keep what the IR says? Code is compared
  byte for byte (after XML unescaping), figures/tables by id or count, image
  references must resolve, pagebreak markers are counted. This is FR-016's
  IR -> EPUB check; it says nothing about IR vs the source PDF (that is the
  golden comparison).
"""
from __future__ import annotations

import json
import re
import posixpath
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from techbook import externals

XHTML = "{http://www.w3.org/1999/xhtml}"
EPUB_NS = "{http://www.idpf.org/2007/ops}"
SVG = "{http://www.w3.org/2000/svg}"
_BLOCK_ID = re.compile(r"p\d+-")  # the id of an IR block (a page, then its place on it)
DEFAULT_JAR = externals.epubcheck_jar()


def epubcheck_available() -> bool:
    return externals.is_file(DEFAULT_JAR) or externals.epubcheck_command() is not None


def run_epubcheck(epub: Path, jar: Path | None = DEFAULT_JAR, java: str | None = None, timeout: float = 300) -> dict:
    """Return {"status": PASS|FAIL|NOT_RUN, "errors", "warnings", "fatal", "messages": [...], "version"}.
    EPUBCheck runs from its jar with Java, or from an ``epubcheck`` launcher (see
    ``techbook.externals``); without either the check is NOT_RUN."""
    launcher = externals.epubcheck_command()
    if not externals.is_file(jar) and launcher is None:
        return {"status": "NOT_RUN", "reason": "EPUBCheck not found: set TECHBOOK_EPUBCHECK_JAR or put epubcheck on the PATH",
                "errors": 0, "warnings": 0, "fatal": 0, "messages": []}
    with tempfile.TemporaryDirectory() as td:
        report = Path(td) / "report.json"
        head = [java or externals.java(), "-jar", str(jar)] if externals.is_file(jar) else [str(launcher)]
        try:
            proc = subprocess.run(head + [str(epub), "--json", str(report)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"status": "NOT_RUN", "reason": f"{type(exc).__name__}: {exc}", "errors": 0, "warnings": 0, "fatal": 0, "messages": []}
        if not report.exists():
            return {"status": "NOT_RUN", "reason": proc.stderr[-500:], "errors": 0, "warnings": 0, "fatal": 0, "messages": []}
        data = json.loads(report.read_text(encoding="utf-8"))
    counts = {"FATAL": 0, "ERROR": 0, "WARNING": 0}
    messages = []
    for m in data.get("messages", []):
        sev = m.get("severity")
        if sev in counts:
            counts[sev] += 1
            loc = (m.get("locations") or [{}])[0]
            messages.append({"severity": sev, "id": m.get("ID"), "message": m.get("message", "")[:300], "path": loc.get("path"), "line": loc.get("line")})
    version = (data.get("checker") or {}).get("checkerVersion", "unknown")
    status = "PASS" if counts["FATAL"] == 0 and counts["ERROR"] == 0 else "FAIL"
    return {"status": status, "errors": counts["ERROR"], "fatal": counts["FATAL"], "warnings": counts["WARNING"], "messages": messages[:200], "version": version}


def _spine(z: zipfile.ZipFile) -> list[str]:
    container = ET.fromstring(z.read("META-INF/container.xml"))
    opf_path = container.find(".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile").attrib["full-path"]
    opf = ET.fromstring(z.read(opf_path))
    o = "{http://www.idpf.org/2007/opf}"
    manifest = {i.attrib["id"]: i.attrib["href"] for i in opf.iter(f"{o}item")}
    base = posixpath.dirname(opf_path)
    return [posixpath.normpath(posixpath.join(base, manifest[r.attrib["idref"]])) for r in opf.iter(f"{o}itemref") if r.attrib.get("idref") in manifest]


def read_epub(epub: Path) -> dict:
    """Ids, code texts, figures, tables, images and pagebreaks found in spine documents."""
    out = {"ids": {}, "pre": [], "img": [], "img_missing": [], "tables": 0, "pagebreaks": 0, "parse_errors": [], "text": [], "by_id": {}}
    with zipfile.ZipFile(epub) as z:
        names = set(z.namelist())
        for doc in _spine(z):
            try:
                root = ET.fromstring(z.read(doc))
            except (ET.ParseError, KeyError) as exc:
                out["parse_errors"].append(f"{doc}: {exc}")
                continue
            base = posixpath.dirname(doc)
            out["text"].append("".join(root.itertext()))
            for el in root.iter():
                tag = el.tag.replace(XHTML, "")
                if "id" in el.attrib:
                    out["ids"][el.attrib["id"]] = tag
                    if _BLOCK_ID.match(el.attrib["id"]):  # a block: what it says and whether it shows a picture
                        out["by_id"][el.attrib["id"]] = {"text": "".join("".join(el.itertext()).split()),
                                                         "pictures": sum(1 for d in el.iter() if d.tag in (f"{XHTML}img", f"{SVG}image"))}
                if tag == "pre":
                    out["pre"].append({"id": el.attrib.get("id"), "text": "".join(el.itertext())})
                elif tag == "img":
                    src = el.attrib.get("src", "")
                    out["img"].append({"src": src, "parent_id": None})
                    if posixpath.normpath(posixpath.join(base, src)) not in names:
                        out["img_missing"].append(src)
                elif tag == "table":
                    out["tables"] += 1
                if el.attrib.get(f"{EPUB_NS}type") == "pagebreak" or el.attrib.get("role") == "doc-pagebreak":
                    out["pagebreaks"] += 1
    return out


SAME_TEXT = ("heading", "paragraph", "caption", "footnote")
HELD_TEXT = ("list", "reference", "callout")
LEFT_OUT = 12  # characters of a block that its element may leave out (a marker, a leader, a page number)


def _within(got: str, want: str) -> bool:
    """``got`` is ``want`` with at most LEFT_OUT characters left out and none added."""
    if len(want) - len(got) > LEFT_OUT or len(got) > len(want):
        return False
    it = iter(want)
    return all(ch in it for ch in got)


def roundtrip(ir: dict, epub: Path) -> dict:
    """Compare IR blocks with what the EPUB actually contains."""
    seen = read_epub(epub)
    pre_by_id = {p["id"]: p["text"] for p in seen["pre"] if p["id"]}
    pre_texts = [p["text"] for p in seen["pre"]]
    code = [b for b in ir["blocks"] if b["kind"] == "code"]
    figures = [b for b in ir["blocks"] if b["kind"] == "figure"]
    tables = [b for b in ir["blocks"] if b["kind"] == "table"]
    issues = []
    code_exact = code_by_content = 0
    for b in code:
        want = b["content"]["logical_text"]
        if pre_by_id.get(b["id"]) == want:
            code_exact += 1
        elif want in pre_texts or want.rstrip("\n") in [t.rstrip("\n") for t in pre_texts]:
            code_by_content += 1  # same text, id not kept
        else:
            issues.append({"severity": "critical", "rule": "roundtrip.code_changed", "message": "code text differs from IR logical_text", "block_id": b["id"], "page_index": b["source_spans"][0]["page_index"], "bbox": None})
    figures_kept = sum(1 for b in figures if b["id"] in seen["ids"])
    if figures_kept < len(figures) and len(seen["img"]) < len(figures) + len(tables):
        issues.append({"severity": "critical", "rule": "roundtrip.figure_missing", "message": f"{len(figures) - figures_kept} figure(s) not found by id and too few images", "block_id": None, "page_index": None, "bbox": None})
    if seen["tables"] < len(tables):
        issues.append({"severity": "critical", "rule": "roundtrip.table_missing", "message": f"{len(tables) - seen['tables']} table(s) missing", "block_id": None, "page_index": None, "bbox": None})
    for src in seen["img_missing"]:
        issues.append({"severity": "critical", "rule": "roundtrip.broken_image_ref", "message": f"image reference does not resolve: {src}", "block_id": None, "page_index": None, "bbox": None})
    # Text blocks whose element is not in the EPUB must at least have their text there
    # (Pandoc rewrites ids); otherwise text was lost between IR and EPUB.
    flat = "".join("".join(seen["text"]).split())
    for b in ir["blocks"]:
        if b["kind"] in ("heading", "paragraph", "list", "caption", "footnote", "reference", "callout") and b["id"] not in seen["ids"]:
            want = "".join(b["content"].get("text", "").split())
            if want and want not in flat:
                issues.append({"severity": "critical", "rule": "roundtrip.text_missing", "message": "block text not found in the EPUB", "block_id": b["id"],
                               "page_index": b["source_spans"][0]["page_index"], "bbox": None})
    # A block whose element is there must also say what the IR says: an element that kept
    # its id and lost or changed its text passed this check before.
    for b in ir["blocks"]:
        el = seen["by_id"].get(b["id"])
        if el is None:
            continue
        kind, c, why = b["kind"], b["content"], None
        want = "".join(str(c.get("text") or "").split())
        if seen["ids"].get(b["id"]) == "section":
            # Pandoc puts a heading's id on the section it opens: the heading is in it
            if want not in el["text"]:
                why = ("roundtrip.text_changed", "the text of the block is not in its section of the EPUB")
        elif kind in SAME_TEXT:
            if want != el["text"]:
                why = ("roundtrip.text_changed", "the text of the block in the EPUB differs from the IR")
        elif kind in HELD_TEXT:
            # a list item is written without its printed marker, a contents entry with its
            # page as a link: the EPUB's text is the IR's with a few characters left out
            page = "".join(str((c.get("toc") or {}).get("label") or "").split())  # a contents entry is followed by its page
            got = el["text"][:-len(page)] if page and el["text"].endswith(page) and not _within(el["text"], want) else el["text"]
            if not _within(got, want):
                why = ("roundtrip.text_changed", "the text of the block in the EPUB is not the text of the IR")
        elif kind == "table" and seen["ids"].get(b["id"]) == "table":
            at = 0
            for cell in sorted(c.get("cells") or [], key=lambda x: (x.get("row", 0), x.get("col", 0))):  # as they are written
                t = "".join(str(cell.get("text") or "").split())
                at = el["text"].find(t, at)
                if at < 0:
                    why = ("roundtrip.table_cell_missing", f"the cell at row {cell.get('row')}, column {cell.get('col')} is not in the table of the EPUB, or not in its place")
                    break
                at += len(t)
        elif kind == "figure" and not el["pictures"]:
            why = ("roundtrip.figure_without_image", "the figure of the EPUB shows no picture")
        if why:
            issues.append({"severity": "critical", "rule": why[0], "message": why[1], "block_id": b["id"],
                           "page_index": b["source_spans"][0]["page_index"], "bbox": None})
    for e in seen["parse_errors"]:
        issues.append({"severity": "critical", "rule": "roundtrip.xhtml_parse_error", "message": e, "block_id": None, "page_index": None, "bbox": None})
    pages = len({b["source_spans"][0]["page_index"] for b in ir["blocks"]})  # a marker is written for every page that has blocks
    return {
        "status": "PASS" if not issues else "FAIL",
        "code_blocks": len(code), "code_exact_by_id": code_exact, "code_exact_by_content": code_by_content,
        "figures": len(figures), "figures_kept_by_id": figures_kept, "images": len(seen["img"]),
        "tables": len(tables), "tables_in_epub": seen["tables"],
        "pagebreaks_expected": pages, "pagebreaks_in_epub": seen["pagebreaks"],
        "ids_kept": sum(1 for b in ir["blocks"] if b["id"] in seen["ids"]), "ids_expected": sum(1 for b in ir["blocks"] if b["kind"] != "page_artifact"),
        "issues": issues,
    }
