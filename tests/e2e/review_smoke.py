"""End-to-end smoke for the review page (`pubify.review.server`; contract TR-M2-REVIEW AC-03).

Builds a three-page PDF, converts it, starts the review server on a free port, applies
five corrections through its HTTP API the way the page does (a kind change, a text
fix, a merge, a split and a Docling re-run of one page), rebuilds, and checks that the
rebuilt book carries every correction, passes EPUBCheck and the round trip, and that
the source PDF is unchanged.

    uv run python tests/e2e/review_smoke.py
"""
from __future__ import annotations

import hashlib
import http.client
import json
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from pubify.convert import convert  # noqa: E402
from pubify.engines import hybrid  # noqa: E402
from pubify.review.server import ReviewApp, make_server  # noqa: E402



def call(port: int, method: str, path: str, token: str | None = None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=900)
    headers = {"Host": f"127.0.0.1:{port}"}
    if token:
        headers["X-Review-Token"] = token
    data = json.dumps(body).encode() if body is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    out = r.read()
    conn.close()
    return r.status, json.loads(out) if out[:1] in (b"{", b"[") else out


def make_pdf(path: Path) -> None:
    """Three pages of prose: four paragraphs on the first, one on each of the others."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    words = "The review page lets a person compare each block with its source and correct it."
    for page, paras in enumerate([4, 1, 1]):
        y = 780
        for k in range(paras):
            c.setFont("Helvetica", 11)
            for line in range(3):
                c.drawString(60, y, f"Page {page} paragraph {k} line {line}. {words}")
                y -= 15
            y -= 22  # a blank line between paragraphs
        c.showPage()
    c.save()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pubify-review-e2e-"))
    pdf = tmp / "three_pages.pdf"
    make_pdf(pdf)
    before = hashlib.sha256(pdf.read_bytes()).hexdigest()
    out, cache = tmp / "book", tmp / "cache"
    convert(pdf, out, tables="native", cache_dir=cache)
    app = ReviewApp(out, pdf, cache_dir=cache, tables="native", author="smoke")
    srv = make_server(app, 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    failures = []
    try:
        book = call(port, "GET", "/api/book")[1]
        paras = [b for b in book["blocks"] if b["kind"] == "paragraph" and b["editable"] and len(b["text"]) > 20]
        if len(paras) < 3:
            print("fixture has too few paragraphs")
            return 1
        first = [x for x in paras if x["spans"][0]["page"] == 0]
        if len(first) < 4:
            print(f"expected four paragraphs on page 0, got {len(first)}")
            return 1
        a, b, c = first[0], first[1], first[3]  # b merges with first[2]
        page_two = max(p["index"] for p in book["pages"])  # no other correction touches it
        edits = [{"action": "set_kind", "block_id": a["id"], "kind": "heading"},
                 {"action": "replace_text", "block_id": b["id"], "text": "REVIEWED TEXT"},
                 {"action": "split", "block_id": c["id"], "at": 10},
                 {"action": "merge_next", "block_id": b["id"]}]
        if hybrid.available() and page_two is not None:
            edits.append({"action": "reparse_page", "page_index": page_two, "engine": "docling"})
        else:
            failures.append("Docling is not installed or every page has a correction: the page re-run was not exercised")
        for e in edits:
            status, res = call(port, "POST", "/api/overrides", app.token, e)
            print(f"{e['action']:13} -> {status}")
            if status != 200:
                failures.append(f"{e['action']}: {res}")
        status, _ = call(port, "POST", "/api/rebuild", app.token, {})
        while True:
            s = call(port, "GET", "/api/status")[1]
            if s["state"] != "running":
                break
            threading.Event().wait(2)
        print("rebuild:", s)
        if s["state"] != "done":
            failures.append(f"rebuild {s}")
        qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
        ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
        by_id = {x["id"]: x for x in ir["blocks"]}
        if by_id.get(a["id"], {}).get("kind") != "heading":
            failures.append("kind change not applied")
        if not by_id.get(b["id"], {}).get("content", {}).get("text", "").startswith("REVIEWED TEXT"):
            failures.append("text fix and merge not applied")
        if f"{c['id']}s1" not in by_id:
            failures.append("split not applied")
        if page_two is not None and hybrid.available() and not any(x["id"].startswith(f"p{page_two}-r") for x in ir["blocks"]):
            failures.append("page re-run not applied")
        if len(qa["overrides_applied"]) != len(edits):
            failures.append(f"ledger has {len(qa['overrides_applied'])} rows for {len(edits)} corrections")
        if qa["epubcheck"]["status"] != "PASS" or qa["roundtrip"]["status"] != "PASS":
            failures.append(f"epubcheck {qa['epubcheck']['status']} roundtrip {qa['roundtrip']['status']}")
        if hashlib.sha256(pdf.read_bytes()).hexdigest() != before:
            failures.append("source PDF changed")
    finally:
        srv.shutdown()
        srv.server_close()
    if failures:
        print("\nFAILURES:\n - " + "\n - ".join(failures))
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
