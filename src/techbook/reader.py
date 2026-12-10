"""Record a device reading test in run-status.json (reader axis, M1 REQ-06).

The result must name the SHA256 of the tested EPUB; a result for a
different build is rejected. After recording, ``verified`` is recomputed: it is
true only when execution is COMPLETE, conformance PASS, fidelity PASS with no
open critical issue, and the reader test PASS (run-status schema rules).
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from techbook import exitcodes, externals, schemas
from techbook.preflight import sha256_file


class RecordError(ValueError):
    pass


def record(out_dir: Path, result_path: Path) -> int:
    result = json.loads(Path(result_path).read_text(encoding="utf-8"))
    problems = schemas.errors("reader-test", result)
    if problems:
        raise RecordError("reader test result rejected: " + "; ".join(problems[:3]))
    from techbook.convert import epub_path
    epub = epub_path(out_dir)
    if not epub.exists():
        raise RecordError(f"no EPUB in {out_dir}")
    if sha256_file(epub) != result["epub_sha256"]:
        raise RecordError("epub_sha256 does not match this EPUB (the result belongs to another build)")
    status_path = out_dir / "run-status.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status["reader"] = {"status": result["status"], "device": result["device"], "os": result["os"], "app": result["app"],
                        "settings": " | ".join(result["settings"])}
    verified = (status["execution"]["status"] == "COMPLETE" and status["conformance"]["status"] == "PASS"
                and status["fidelity"]["status"] == "PASS" and status["fidelity"].get("open_critical_issues", 1) == 0
                and result["status"] == "PASS")
    status["verified"] = verified
    status["artifact_label"] = "book" if verified else "preview"
    if verified:
        status["exit_code"] = exitcodes.OK
    elif result["status"] == "FAIL":
        status["exit_code"] = exitcodes.VERIFY_FAILURE
    problems = schemas.errors("run-status", status)
    if problems:
        raise RecordError("updated status would be invalid: " + "; ".join(problems[:3]))
    (out_dir / "reader-test.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = status_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, status_path)
    return status["exit_code"]


LAYOUT = Path(__file__).parent / "review" / "epub_layout.py"  # run with a Playwright Python


def check_path(out_dir: Path, engine: str = "chromium") -> Path:
    """Where the check of one engine is written: Chromium's keeps the name of ADR-087."""
    return out_dir / ("reader-check.json" if engine == "chromium" else f"reader-check.{engine}.json")


def layout_check(out_dir: Path, widths: list[int] | None = None, font_scales: list[float] | None = None,
                 engine: str = "chromium") -> dict:
    """Lay the book out in a browser at phone sizes and write what does not fit to
    ``reader-check.json`` (ADR-087), or with ``engine="webkit"`` to
    ``reader-check.webkit.json`` (ADR-095). A hint for whoever reads the book on a
    device: it changes neither the reader axis nor ``verified``."""
    from techbook.convert import epub_path
    epub = epub_path(out_dir)
    if not epub.exists():
        raise RecordError(f"no EPUB in {out_dir}")
    py = externals.playwright_python()
    if not externals.is_file(py):
        raise RecordError("the check needs a Python with Playwright and Chromium: set TECHBOOK_PLAYWRIGHT_PY "
                          "(or \"playwright_python\" in ~/.techbook/config.json) to its python executable")
    target = check_path(out_dir, engine)
    tmp = target.with_suffix(".tmp")
    cmd = [str(py), str(LAYOUT), str(epub), str(tmp), "--engine", engine]
    cmd += [a for w in widths or [] for a in ("--width", str(w))] + [a for s in font_scales or [] for a in ("--font-scale", str(s))]
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode != 0:
        tmp.unlink(missing_ok=True)
        said = done.stderr.strip()
        if "playwright install" in said:  # the browser is not downloaded
            raise RecordError(f"Playwright has no {engine} browser: run \"{py} -m playwright install {engine}\"")
        raise RecordError("the browser check failed: " + (said.splitlines() or ["no message"])[-1])
    report = json.loads(tmp.read_text(encoding="utf-8"))
    report["epub_sha256"] = sha256_file(epub)
    problems = schemas.errors("reader-check", report)
    if problems:
        tmp.unlink(missing_ok=True)
        raise RecordError("the check wrote an invalid report: " + "; ".join(problems[:3]))
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, target)
    return report
