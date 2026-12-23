"""End-to-end smoke for `pubify convert-batch` (contract TR-M1 AC-03).

* a batch of three synthetic PDFs where one is unreadable: the bad one fails
  with exit 3, the others finish (failure isolation, US-06);
* the same batch with --resume skips finished books;
* every finished book passes EPUBCheck and the IR/EPUB round trip and has
  chapter documents and a page list.

    uv run python tests/e2e/batch_smoke.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from pubify.convert import epub_path

ROOT = Path(__file__).resolve().parents[2]
SYN = ROOT / "tests" / "fixtures" / "synthetic"


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pubify", *args], capture_output=True, text=True, encoding="utf-8", cwd=ROOT)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pubify-batch-e2e-"))
    out, cache = tmp / "books", tmp / "cache"
    pdfs = [str(SYN / "text_mixed.pdf"), str(SYN / "not_a_pdf.pdf"), str(SYN / "mixed.pdf")]
    failures = []

    first = cli("convert-batch", *pdfs, "--out-dir", str(out), "--tables", "native", "--cache-dir", str(cache))
    books = {b["file_name"]: b for b in json.loads((out / "batch-status.json").read_text(encoding="utf-8"))["books"]}
    print("first run:", {k: (v["status"], v.get("exit_code")) for k, v in books.items()}, "exit", first.returncode)
    if first.returncode != 3 or books["not_a_pdf.pdf"]["exit_code"] != 3:
        failures.append("unreadable input should fail with 3 and make the batch exit 3")
    for name in ("text_mixed.pdf", "mixed.pdf"):
        b = books[name]
        if b["status"] != "done" or b["exit_code"] != 2:
            failures.append(f"{name}: {b}")
            continue
        qa = json.loads((out / b["output"] / "qa-report.json").read_text(encoding="utf-8"))
        with zipfile.ZipFile(epub_path(out / b["output"])) as z:
            docs = [n for n in z.namelist() if n.endswith(".xhtml") and not n.endswith("nav.xhtml")]
            nav = z.read("EPUB/nav.xhtml").decode("utf-8")
        print(f"  {name}: epubcheck={qa['epubcheck']['status']} roundtrip={qa['roundtrip']['status']} docs={len(docs)} sections={qa['sections']} "
              f"coverage missing={qa['coverage']['missing_pages']}")
        if qa["epubcheck"]["status"] != "PASS" or qa["roundtrip"]["status"] != "PASS":
            failures.append(f"{name}: checks {qa['epubcheck']['status']}/{qa['roundtrip']['status']}")
        if 'epub:type="page-list"' not in nav or qa["coverage"]["missing_pages"]:
            failures.append(f"{name}: page list or coverage")

    second = cli("convert-batch", *pdfs, "--out-dir", str(out), "--tables", "native", "--cache-dir", str(cache), "--resume")
    again = {b["file_name"]: b["status"] for b in json.loads((out / "batch-status.json").read_text(encoding="utf-8"))["books"]}
    print("resume run:", again, "exit", second.returncode)
    if again["text_mixed.pdf"] != "skipped" or again["mixed.pdf"] != "skipped" or again["not_a_pdf.pdf"] != "failed":
        failures.append(f"resume did not skip finished books: {again}")

    if failures:
        print("\nFAILURES:\n - " + "\n - ".join(failures))
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
