"""End-to-end smoke for `techbook restyle` (contract TR-M2-PROFILE AC-03).

Converts a public synthetic fixture with pictures, then rebuilds its EPUB with the
compact profile and back with the default one through the real CLI, and checks that
no extraction ran (the stage cache is untouched, content.json is unchanged), that each
EPUB passes EPUBCheck and the round trip, that compact images are smaller, and that
going back to the default profile gives the first EPUB again, file by file.

    uv run python tests/e2e/restyle_smoke.py
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.fixtures.synthetic.make_fixtures import ensure_fixtures  # noqa: E402

SYN = ROOT / "tests" / "fixtures" / "synthetic"


def cli(*args: str) -> int:
    return subprocess.run([sys.executable, "-m", "techbook", *args], capture_output=True, text=True, encoding="utf-8", cwd=ROOT).returncode


def tree(path: Path) -> dict[str, str]:
    return {str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(path.rglob("*")) if p.is_file()}


def epub_files(out: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(next(out.glob("*.epub"))) as z:
        return {n: re.sub(rb'<meta property="dcterms:modified">[^<]*</meta>', b"", z.read(n)) for n in z.namelist()}


def main() -> int:
    ensure_fixtures(SYN)
    pdf = SYN / "mixed.pdf"
    tmp = Path(tempfile.mkdtemp(prefix="techbook-restyle-e2e-"))
    out, cache = tmp / "book", tmp / "cache"
    failures = []
    if cli("convert", str(pdf), "--out", str(out), "--tables", "native", "--cache-dir", str(cache)) != 2:
        print("conversion failed")
        return 1
    first = epub_files(out)
    content = (out / "content.json").read_bytes()
    cached = tree(cache)
    for profile in ("compact", "default"):
        rc = cli("restyle", str(out), "--pdf", str(pdf), "--profile", profile)
        qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
        print(f"restyle {profile:8} exit={rc} epubcheck={qa['epubcheck']['status']} roundtrip={qa['roundtrip']['status']} timings={qa['timings']}")
        if rc != 2:
            failures.append(f"{profile}: exit {rc}")
        if qa["epubcheck"]["status"] != "PASS" or qa["roundtrip"]["status"] != "PASS":
            failures.append(f"{profile}: epubcheck {qa['epubcheck']['status']} roundtrip {qa['roundtrip']['status']}")
        if qa.get("profile", {}).get("name") != profile or "restyled" not in qa:
            failures.append(f"{profile}: profile or restyle not recorded")
        if set(qa["timings"]) - {"render", "write", "epubcheck", "total"}:
            failures.append(f"{profile}: stages other than publishing ran: {sorted(qa['timings'])}")
        if (out / "content.json").read_bytes() != content:
            failures.append(f"{profile}: content.json changed")
        if tree(cache) != cached:
            failures.append(f"{profile}: the stage cache changed (extraction ran)")
        files = epub_files(out)
        if profile == "compact":
            images = [n for n in first if n.startswith("EPUB/img/")]
            if not images or sum(len(files[n]) for n in images) >= sum(len(first[n]) for n in images):
                failures.append("compact images are not smaller")
        elif files != first:
            failures.append("restyling back to default did not give the first EPUB")
    if failures:
        print("\nFAILURES:\n - " + "\n - ".join(failures))
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
