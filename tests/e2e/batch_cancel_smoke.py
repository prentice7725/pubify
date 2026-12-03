"""End-to-end smoke for cancelling `techbook convert-batch` (contract TR-M2-BATCH AC-02).

Runs the real CLI on a folder of synthetic PDFs, serially and with --jobs 2, and
interrupts it while a book is being converted (Ctrl+Break on Windows, which the CLI
treats as Ctrl+C, and SIGINT elsewhere). Checks that the command exits 130 at once,
that batch-status.json is kept with state 'cancelled' and follows its schema, that no
worker process outlives the command, and that --resume skips the finished books and
converts the rest.

    uv run python tests/e2e/batch_cancel_smoke.py
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from techbook import schemas  # noqa: E402
from tests.fixtures.synthetic.make_fixtures import ensure_fixtures  # noqa: E402

SYN = ROOT / "tests" / "fixtures" / "synthetic"
BOOKS = 6
PAGES_PER_BOOK = 60


def status(out: Path) -> dict | None:
    try:
        return json.loads((out / "batch-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def make_book(path: Path, k: int) -> None:
    """A book of many synthetic pages (a few seconds to convert), distinct per k."""
    import pypdfium2 as pdfium

    src = pdfium.PdfDocument(str(SYN / "mixed.pdf"))
    doc = pdfium.PdfDocument.new()
    for _ in range(max(1, PAGES_PER_BOOK // len(src))):
        doc.import_pages(src)
    doc.save(str(path))
    doc.close()
    src.close()
    with path.open("ab") as f:  # distinct bytes, so each is its own book
        f.write(f"\n% book {k}\n".encode())


def book_dir(book: dict) -> Path:
    from techbook.convert import _book_dir

    return _book_dir(Path("."), Path(book["path"]))


def interrupt(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        proc.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        proc.send_signal(signal.SIGINT)


def run_case(name: str, folder: Path, out: Path, jobs: int, failures: list[str]) -> None:
    args = [sys.executable, "-m", "techbook", "convert-batch", str(folder), "--out-dir", str(out), "--tables", "native", "--no-epubcheck",
            "--jobs", str(jobs), "--force"]  # picture-heavy synthetic books: convert them anyway (ADR-027)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", creationflags=flags)
    # wait until a book is running after at least one has finished
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline and proc.poll() is None:
        st = status(out)
        if st and st["counts"]["running"] and st["counts"]["done"]:
            break
        time.sleep(0.05)
    if proc.poll() is not None:
        failures.append(f"{name}: the batch ended before it could be interrupted")
        return
    family = [c.pid for c in psutil.Process(proc.pid).children(recursive=True)]
    time.sleep(1)  # well inside the running books, which take several seconds each
    busy = {b["file_name"] for b in status(out)["books"] if b["status"] == "running"}
    t = time.monotonic()
    interrupt(proc)
    try:
        _, err = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        failures.append(f"{name}: the batch did not stop within 60 s")
        return
    stop = time.monotonic() - t
    st = status(out)
    books = [b["status"] for b in st["books"]]
    print(f"{name}: exit={proc.returncode} stopped in {stop:.1f}s state={st['state']} books={books}")
    print("  " + "\n  ".join(err.strip().splitlines()[-4:]))
    if proc.returncode != 130:
        failures.append(f"{name}: exit {proc.returncode}, expected 130")
    if st["state"] != "cancelled" or schemas.errors("batch-status", st):
        failures.append(f"{name}: status {st['state']} {schemas.errors('batch-status', st)[:2]}")
    if "running" in books or "pending" in books or "cancelled" not in books or "done" not in books:
        failures.append(f"{name}: book states {books}")
    time.sleep(1)
    alive = [pid for pid in family if psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE]
    if alive:
        failures.append(f"{name}: processes left running: {alive}")
        for pid in alive:
            psutil.Process(pid).kill()
    done = {b["file_name"] for b in st["books"] if b["status"] == "done"}
    # with workers, a book can finish in the moment between Ctrl+C and the kill: it is
    # marked cancelled but its output is whole (run-status.json is written last), and
    # resume rightly keeps it. Every other cancelled book must be converted again.
    whole = {b["file_name"] for b in st["books"] if (out / book_dir(b)).joinpath("run-status.json").exists()}
    if not done <= whole:
        failures.append(f"{name}: finished books without run-status.json: {sorted(done - whole)}")
    if not busy or busy & whole:
        failures.append(f"{name}: books being converted at Ctrl+C {sorted(busy)} must be stopped, not finished ({sorted(busy & whole)})")

    again = subprocess.run(args + ["--resume"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    st2 = status(out)
    after = {b["file_name"]: b["status"] for b in st2["books"]}
    print(f"{name} resume: exit={again.returncode} state={st2['state']} books={list(after.values())}")
    if again.returncode != 2 or st2["state"] != "finished":
        failures.append(f"{name}: resume exit {again.returncode} state {st2['state']}")
    if {n for n, s in after.items() if s == "skipped"} != whole or any(s not in ("done", "skipped") for s in after.values()):
        failures.append(f"{name}: resume should skip exactly the books with whole output {sorted(whole)}: {after}")
    if any(after[n] != "done" for n in busy):
        failures.append(f"{name}: the stopped books {sorted(busy)} were not converted again: {after}")


def main() -> int:
    ensure_fixtures(SYN)
    tmp = Path(tempfile.mkdtemp(prefix="techbook-cancel-e2e-"))
    folder = tmp / "in"
    folder.mkdir()
    for k in range(BOOKS):
        make_book(folder / f"book{k}.pdf", k)
    failures: list[str] = []
    run_case("serial", folder, tmp / "serial", 1, failures)
    run_case("jobs=2", folder, tmp / "parallel", 2, failures)
    if failures:
        print("\nFAILURES:\n - " + "\n - ".join(failures))
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
