"""Record a device reading test in run-status.json (reader axis, M1 REQ-06).

The result must name the SHA256 of the tested EPUB; a result for a
different build is rejected. After recording, ``verified`` is recomputed: it is
true only when execution is COMPLETE, conformance PASS, fidelity PASS with no
open critical issue, and the reader test PASS (run-status schema rules).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from techbook import exitcodes, schemas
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
