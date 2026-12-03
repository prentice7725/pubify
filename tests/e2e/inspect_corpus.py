"""End-to-end smoke for `techbook inspect` (contract AC-02 / AC-03).

Runs the real CLI as a subprocess on every PDF in a corpus directory (and,
optionally, the synthetic fixtures) and checks:

* the process exit code is in the contract set {0, 2, 3, 4} and equals the
  report's ``execution.exit_code``;
* the written report is valid against ``schemas/preflight.schema.json``;
* the input SHA256 is unchanged and the report says so;
* (fixtures) classification / exit code match ``expected.json``;
* (--check-immutable) the corpus directory gains no files and no PDF changes.

Reports go to a fresh temporary directory unless ``--out`` is given (e.g.
``--out output/inspect``), so verification runs do not change the workspace.
Exit 0 only if every check passes.

    uv run python tests/e2e/inspect_corpus.py --corpus target --fixtures tests/fixtures/synthetic
    uv run python tests/e2e/inspect_corpus.py --corpus target --check-immutable
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from techbook import schemas  # noqa: E402

CONTRACT_EXIT_CODES = {0, 2, 3, 4}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def snapshot(d: Path) -> dict[str, str]:
    return {str(p.relative_to(d)): sha(p) for p in sorted(d.rglob("*")) if p.is_file()}


def run_inspect(pdf: Path, out_dir: Path) -> tuple[int, dict | None, float, str]:
    out = out_dir / (pdf.stem + ".inspect.json")
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "techbook", "inspect", str(pdf), "--output", str(out)],
        capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
    )
    elapsed = time.monotonic() - t0
    report = json.loads(out.read_text(encoding="utf-8")) if out.exists() else None
    return proc.returncode, report, elapsed, proc.stderr.strip()


def check_report(pdf: Path, rc: int, report: dict | None, sha_before: str) -> list[str]:
    fails = []
    if rc not in CONTRACT_EXIT_CODES:
        fails.append(f"exit code {rc} not in contract set")
    if report is None:
        return fails + ["no report written"]
    problems = schemas.errors("preflight", report)
    if problems:
        fails.append("schema: " + "; ".join(problems[:3]))
    if report["execution"]["exit_code"] != rc:
        fails.append(f"process exit {rc} != report exit {report['execution']['exit_code']}")
    if not report["input"]["unchanged"] or report["input"]["sha256_before"] != sha_before or sha(pdf) != sha_before:
        fails.append("input hash changed")
    if report["input"]["file_name"] != pdf.name:
        fails.append("file_name mismatch")
    return fails


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--fixtures", type=Path)
    ap.add_argument("--check-immutable", action="store_true")
    ap.add_argument("--out", type=Path, default=None, help="report directory (default: new temp dir)")
    ns = ap.parse_args()

    corpus = (ROOT / ns.corpus) if not ns.corpus.is_absolute() else ns.corpus
    pdfs = sorted(corpus.glob("*.pdf"))
    if not pdfs:
        print(f"FAIL: no PDFs in {corpus}")
        return 1
    if ns.out is None:
        ns.out = Path(tempfile.mkdtemp(prefix="techbook-e2e-"))
    ns.out.mkdir(parents=True, exist_ok=True)
    print(f"reports: {ns.out}")
    before = snapshot(corpus) if ns.check_immutable else None

    failures: list[str] = []
    print(f"{'file':48} {'exit':>4} {'kind':7} {'pages':>5} {'lang':14} {'sec':>6}")
    for pdf in pdfs:
        h = sha(pdf)
        rc, report, elapsed, err = run_inspect(pdf, ns.out / "corpus")
        fails = check_report(pdf, rc, report, h)
        if report:
            langs = ",".join(f"{x['language']}:{x['share']:.2f}" for x in report["classification"]["languages"][:2])
            print(f"{pdf.name[:48]:48} {rc:>4} {report['classification']['kind']:7} {report['execution']['pages_examined']:>5} {langs:14} {elapsed:6.1f}")
        failures += [f"{pdf.name}: {f}" for f in fails]
        if fails and err:
            print("   stderr:", err[:300])

    if ns.fixtures:
        fx = (ROOT / ns.fixtures) if not ns.fixtures.is_absolute() else ns.fixtures
        expected = json.loads((fx / "expected.json").read_text(encoding="utf-8"))
        for name, exp in sorted(expected.items()):
            pdf = fx / name
            h = sha(pdf)
            rc, report, _, _ = run_inspect(pdf, ns.out / "fixtures")
            fails = check_report(pdf, rc, report, h)
            if report:
                if rc != exp["exit_code"]:
                    fails.append(f"exit {rc} != expected {exp['exit_code']}")
                if report["classification"]["kind"] != exp["kind"]:
                    fails.append(f"kind {report['classification']['kind']} != expected {exp['kind']}")
            print(f"fixture {name:36} exit={rc} kind={report['classification']['kind'] if report else '-'} {'OK' if not fails else 'FAIL'}")
            failures += [f"fixture {name}: {f}" for f in fails]

    if ns.check_immutable:
        after = snapshot(corpus)
        if after != before:
            added = set(after) - set(before)
            changed = {k for k in before if after.get(k) != before[k]}
            failures.append(f"corpus changed: added={sorted(added)} changed_or_removed={sorted(changed)}")
        else:
            print(f"immutable: {len(before)} corpus files unchanged (sha256)")

    if failures:
        print("\nFAILURES:")
        for f in failures:
            print(" -", f)
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
