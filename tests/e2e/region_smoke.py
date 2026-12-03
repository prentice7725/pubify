"""End-to-end smoke for regions marked in the review page (contract TR-M2-REGION AC-02).

Builds a three-page PDF (a diagram of scattered labels, indented code, a ruled table),
converts it, starts the real review server and, through its HTTP API as the page does:

* marks a figure, a code and a table region; a bad rectangle is refused;
* removes one region and adds it again (the page lists and draws them from the book);
* rebuilds and checks that each region became one block of its kind with the covered
  blocks gone, that the EPUB passes EPUBCheck and the round trip, and that the page
  served to the browser carries the region tools.

    uv run python tests/e2e/region_smoke.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from techbook.convert import convert  # noqa: E402
from techbook.engines import hybrid  # noqa: E402
from techbook.review.server import ReviewApp, make_server  # noqa: E402
from tests.e2e.review_smoke import call  # noqa: E402
from tests.test_region import CODE, FIG, TABLE, make_pdf  # noqa: E402


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="techbook-region-e2e-"))
    pdf, out, cache = tmp / "regions.pdf", tmp / "book", tmp / "cache"
    make_pdf(pdf)
    if convert(pdf, out, tables="native", cache_dir=cache) != 2:
        print("conversion failed")
        return 1
    failures: list[str] = []
    app = ReviewApp(out, pdf, cache_dir=cache, tables="native", author="e2e")
    srv = make_server(app, 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, page = call(port, "GET", "/")
        html = page.decode("utf-8")
        if status != 200 or 'id="draw"' not in html or "set_region" not in html or 'id="regionkind"' not in html:
            failures.append("the review page lacks the region tools")

        status, raw = call(port, "POST", "/api/overrides", app.token, {"action": "set_region", "page_index": 0, "bbox": [0, 0, 9000, 10], "region_kind": "figure"})
        print("bad rectangle:", status, raw.get("error"))
        if status == 200:
            failures.append("a rectangle off the page was accepted")

        ids = {}
        for kind, page_index, box in (("figure", 0, FIG), ("code", 1, CODE), ("table", 2, TABLE)):
            status, raw = call(port, "POST", "/api/overrides", app.token,
                                  {"action": "set_region", "page_index": page_index, "bbox": box, "region_kind": kind, "reason": f"e2e {kind}"})
            if status != 200:
                failures.append(f"{kind} region refused: {raw}")
                continue
            ids[kind] = raw["id"]
        status, _ = call(port, "POST", f"/api/overrides/{ids['code']}/delete", app.token, {})
        status2, raw = call(port, "POST", "/api/overrides", app.token, {"action": "set_region", "page_index": 1, "bbox": CODE, "region_kind": "code"})
        ids["code"] = raw["id"]
        book = call(port, "GET", "/api/book")[1]
        regions = [(o["page_index"], o["region_kind"]) for o in book["overrides"] if o["action"] == "set_region"]
        print("regions in the book:", regions)
        if status != 200 or status2 != 200 or sorted(regions) != [(0, "figure"), (1, "code"), (2, "table")]:
            failures.append(f"removing and adding a region again: {regions}")

        app.rebuild(wait=True)
        print("rebuild:", app.status)
        if app.status["state"] != "done":
            failures.append(f"rebuild {app.status}")
        else:
            ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
            qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
            print(f"epubcheck={qa['epubcheck']['status']} roundtrip={qa['roundtrip']['status']} docling={hybrid.available()}")
            if qa["epubcheck"]["status"] != "PASS" or qa["roundtrip"]["status"] != "PASS":
                failures.append(f"checks {qa['epubcheck']['status']}/{qa['roundtrip']['status']}")
            for kind, page_index in (("figure", 0), ("code", 1), ("table", 2)):
                blocks = [b for b in ir["blocks"] if b["source_spans"][0]["page_index"] == page_index]
                mine = [b for b in blocks if b["id"] == f"p{page_index}-{ids[kind]}"]
                print(f"  page {page_index}: {[b['kind'] for b in blocks]}")
                if len(mine) != 1 or mine[0]["kind"] != kind or [b["kind"] for b in blocks] != ["paragraph", kind, "paragraph"]:
                    failures.append(f"page {page_index}: expected paragraph, {kind}, paragraph")
            code = next(b for b in ir["blocks"] if b["id"] == f"p1-{ids['code']}")
            if "        return 'hi ' + name\n" not in code["content"]["logical_text"]:
                failures.append("code region lost its indentation")
            table = next(b for b in ir["blocks"] if b["id"] == f"p2-{ids['table']}")
            texts = {c["text"] for c in table["content"]["cells"]}
            if not {"Name", "alpha", "link"} <= texts:
                failures.append(f"table cells {sorted(texts)}")
            applied = [r for r in qa["overrides_applied"] if r["action"] == "set_region"]
            if len(applied) != 3 or not all(r["before"]["blocks"] for r in applied):
                failures.append("the ledger does not keep the replaced blocks")
    finally:
        srv.shutdown()
    if failures:
        print("\nFAILURES:\n - " + "\n - ".join(failures))
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
