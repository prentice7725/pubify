"""End-to-end smoke for `techbook convert-batch` and `record-reader` (contract TR-M1 AC-03).

* a batch of three synthetic PDFs where one is unreadable: the bad one fails
  with exit 3, the others finish (failure isolation, US-06);
* the same batch with --resume skips finished books;
* every finished book passes EPUBCheck and the IR/EPUB round trip and has
  chapter documents and a page list;
* a device result recorded with `record-reader` fills the reader axis, and a
  result for another build is rejected.

    uv run python tests/e2e/batch_smoke.py
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from techbook.convert import epub_path

ROOT = Path(__file__).resolve().parents[2]
SYN = ROOT / "tests" / "fixtures" / "synthetic"


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "techbook", *args], capture_output=True, text=True, encoding="utf-8", cwd=ROOT)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="techbook-batch-e2e-"))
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

    book = out / books["text_mixed.pdf"]["output"]
    sha = hashlib.sha256((epub_path(book)).read_bytes()).hexdigest()
    result = {"schema": "techbook.reader-test", "schema_version": "0.2", "epub_sha256": sha, "device": "synthetic", "os": "n/a", "app": "n/a",
              "settings": ["font M"], "checks": [{"id": "R01", "status": "PASS"}], "status": "PASS", "tester": "e2e", "tested_at": "2026-11-25"}
    (tmp / "ok.json").write_text(json.dumps(result), encoding="utf-8")
    rec = cli("record-reader", str(book), "--result", str(tmp / "ok.json"))
    status = json.loads((book / "run-status.json").read_text(encoding="utf-8"))
    print("record-reader:", rec.returncode, status["reader"]["status"], status["verified"])
    if status["reader"]["status"] != "PASS" or status["verified"] is not False:
        failures.append("reader axis not recorded, or verified without fidelity")
    result["epub_sha256"] = "0" * 64
    (tmp / "bad.json").write_text(json.dumps(result), encoding="utf-8")
    if cli("record-reader", str(book), "--result", str(tmp / "bad.json")).returncode != 3:
        failures.append("a result for another build was accepted")

    if failures:
        print("\nFAILURES:\n - " + "\n - ".join(failures))
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
