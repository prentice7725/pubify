"""End-to-end smoke for `techbook convert` (contract TR-M0C AC-02).

Converts the public synthetic fixtures with both writers through the real CLI
into a temporary directory and checks: exit code contract, EPUBCheck PASS,
IR/EPUB round trip PASS, schema-valid status and QA files, unchanged inputs,
and that an unreadable file exits with 3.

    uv run python tests/e2e/convert_smoke.py
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from techbook import schemas  # noqa: E402
from tests.fixtures.synthetic_m0b.make_fixtures import HERE as M0B, ensure_fixtures  # noqa: E402

SYN = ROOT / "tests" / "fixtures" / "synthetic"
INPUTS = [SYN / "text_mixed.pdf", SYN / "geometry_rotated.pdf", SYN / "mixed.pdf", M0B / "code_features.pdf", M0B / "code_layouts.pdf", M0B / "code_boxes.pdf"]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


CACHE = Path(tempfile.mkdtemp(prefix="techbook-convert-e2e-cache-"))


def run(pdf: Path, out: Path, writer: str) -> int:
    # Both writers share the stage cache, so Docling runs once per fixture.
    return subprocess.run([sys.executable, "-m", "techbook", "convert", str(pdf), "--out", str(out), "--writer", writer, "--cache-dir", str(CACHE)],
                          capture_output=True, text=True, encoding="utf-8", cwd=ROOT).returncode


def check(pdf: Path, tmp: Path) -> tuple[list[str], list[str]]:
    """Both writers for one fixture, one after the other so they share its cache."""
    lines, failures = [], []
    before = sha(pdf)
    for writer in ("direct", "pandoc"):
        out = tmp / f"{pdf.stem}-{writer}"
        rc = run(pdf, out, writer)
        status = json.loads((out / "run-status.json").read_text(encoding="utf-8"))
        qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
        problems = schemas.errors("run-status", status) + schemas.errors("qa-report", qa)
        rt = qa["roundtrip"]
        code_ok = rt["code_exact_by_id"] + rt["code_exact_by_content"] == rt["code_blocks"]
        lines.append(f"{pdf.name:22} {writer:6} exit={rc} epubcheck={qa['epubcheck']['status']}({qa['epubcheck'].get('errors')}e/{qa['epubcheck'].get('warnings')}w) "
                     f"roundtrip={rt['status']} code={rt['code_exact_by_id']}+{rt['code_exact_by_content']}/{rt['code_blocks']} "
                     f"ids={rt['ids_kept']}/{rt['ids_expected']} pagebreaks={rt['pagebreaks_in_epub']}/{rt['pagebreaks_expected']}")
        if rc != 2:
            failures.append(f"{pdf.name}/{writer}: exit {rc} != 2")
        if qa["epubcheck"]["status"] != "PASS":
            failures.append(f"{pdf.name}/{writer}: EPUBCheck {qa['epubcheck']['status']} {qa['epubcheck'].get('messages', [])[:2]}")
        if rt["status"] != "PASS" or not code_ok:
            failures.append(f"{pdf.name}/{writer}: round trip {rt['status']} code_ok={code_ok}")
        if problems:
            failures.append(f"{pdf.name}/{writer}: schema {problems[:2]}")
    if sha(pdf) != before:
        failures.append(f"{pdf.name}: input changed")
    return lines, failures


def main() -> int:
    from concurrent.futures import ThreadPoolExecutor

    ensure_fixtures(M0B)
    tmp = Path(tempfile.mkdtemp(prefix="techbook-convert-e2e-"))
    failures = []
    # Each conversion is its own process; the fixtures run side by side (REQ-04) and
    # report in input order.
    with ThreadPoolExecutor(max_workers=len(INPUTS) + 1) as pool:
        bad = pool.submit(run, SYN / "not_a_pdf.pdf", tmp / "bad", "direct")
        results = list(pool.map(lambda pdf: check(pdf, tmp), INPUTS))
        rc = bad.result()
    for lines, fails in results:
        print("\n".join(lines))
        failures += fails
    print(f"{'not_a_pdf.pdf':22} direct exit={rc}")
    if rc != 3:
        failures.append(f"not_a_pdf.pdf: exit {rc} != 3")
    if failures:
        print("\nFAILURES:\n - " + "\n - ".join(failures))
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
