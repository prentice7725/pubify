"""What a conversion is doing: stages heard while it runs, and the log of a run (ADR-102)."""
from __future__ import annotations

import io
import subprocess
import sys

import pytest

from pubify import progress
from pubify.app.server import AppError, Library, make_server
from pubify.convert import convert
from tests.test_app import _request


def test_a_conversion_tells_its_stages_in_order_and_counts_the_pages(synthetic_dir, tmp_path):
    heard = []
    with progress.listen(lambda stage, done, total: heard.append((stage, done, total))):
        convert(synthetic_dir / "text_mixed.pdf", tmp_path / "out", epubcheck=False, tables="native")
    stages = list(dict.fromkeys(s for s, _, _ in heard))
    assert stages == ["preflight", "native", "structure", "preserve", "render", "write", "roundtrip"]
    assert all(s in progress.STAGES for s in stages)
    pages = [(d, t) for s, d, t in heard if s == "native"]
    assert pages[0][0] == 0 and pages[-1][0] == pages[-1][1] > 0  # from none of the pages to all of them
    assert [d for d, _ in pages] == sorted(d for d, _ in pages)
    # nobody listening, and a listener that fails: the book is converted all the same
    assert progress.report("native", 1, 2) is None
    with progress.listen(lambda *_: 1 / 0):
        assert convert(synthetic_dir / "text_mixed.pdf", tmp_path / "out2", epubcheck=False, tables="native") in (0, 2)


def test_the_log_has_a_line_for_a_stage_its_time_and_the_traceback_of_a_failure(tmp_path):
    shown = []
    log = progress.Log(tmp_path / "book" / "convert.log", echo=shown.append, label="book", every=3600)
    log("native", 0, 10)
    log("native", 5, 10)   # not yet time for another line
    log("native", 10, 10)  # the last page is always told
    log("write")
    log.finish("exit code 2")
    text = (tmp_path / "book" / "convert.log").read_text(encoding="utf-8")
    lines = [ln.split("  ", 1)[1] for ln in text.splitlines()]
    assert lines[0] == "native 0/10 pages" and lines[1] == "native 10/10 pages"
    assert lines[2].startswith("native took ") and lines[3] == "write" and lines[4].startswith("write took ")
    assert lines[5].startswith("exit code 2 (total ")
    assert len(shown) == len(lines) and all("book: " in s for s in shown)

    again = progress.Log(tmp_path / "book" / "convert.log")  # a new run replaces the log of the one before
    again("preflight")
    try:
        raise ValueError("no such page")
    except ValueError as exc:
        again.failed(exc)
    text = (tmp_path / "book" / "convert.log").read_text(encoding="utf-8")
    assert "native" not in text and "FAILED after" in text and "ValueError: no such page" in text and "Traceback" in text


def test_the_app_shows_how_far_a_conversion_is_and_keeps_its_log(synthetic_dir, tmp_path, monkeypatch):
    lib = Library(tmp_path / "lib", tables="native", convert_opts={"epubcheck": False})
    printed = []
    lib.echo = printed.append
    data = (synthetic_dir / "text_mixed.pdf").read_bytes()
    book_id = lib.add("내 책.pdf", io.BytesIO(data), len(data))
    with pytest.raises(AppError):
        lib.log(book_id)
    assert lib.books()[0]["log"] is False

    seen = []
    report = progress.report

    def watching(stage, done=None, total=None):
        report(stage, done, total)
        seen.append({k: lib.books()[0].get(k) for k in ("state", "stage", "done", "total")})

    monkeypatch.setattr(progress, "report", watching)
    lib.enqueue(book_id)
    lib.wait()
    monkeypatch.setattr(progress, "report", report)
    assert all(s["state"] == "running" for s in seen)
    assert {"state": "running", "stage": "native", "done": 0, "total": seen[1]["total"]} in seen and seen[-1]["stage"] == "roundtrip"

    book = lib.books()[0]
    assert book["state"] == "done" and book["log"] is True and "stage" not in book
    text = lib.log(book_id)
    assert "convert" in text.splitlines()[0] and "pages, options" in text.splitlines()[0]
    assert "native took " in text and "exit code " in text.splitlines()[-1]
    assert any("내 책.pdf: " in line and "write" in line for line in printed)

    server, _ = make_server(lib)
    port = server.server_address[1]
    import threading

    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, headers, body = _request(port, "GET", f"/api/books/{book_id}/log")
        assert status == 200 and headers["Content-Type"].startswith("text/plain") and body.decode("utf-8") == text
        assert _request(port, "GET", "/api/books/0123456789abcdef/log")[0] == 404
    finally:
        server.shutdown()
        server.server_close()

    # a conversion that fails: the page gets one line, the log the traceback
    import pubify.convert

    def broken(*_, **__):
        raise RuntimeError("the reader stopped")

    monkeypatch.setattr(pubify.convert, "convert", broken)
    lib.enqueue(book_id)
    lib.wait()
    book = lib.books()[0]
    assert book["state"] == "failed" and book["message"] == "RuntimeError: the reader stopped" and book["log"] is True
    text = lib.log(book_id)
    assert "FAILED after" in text and "Traceback" in text and "the reader stopped" in text


def test_the_command_prints_the_stages_writes_a_log_and_can_be_quiet(synthetic_dir, tmp_path):
    def run(*extra):
        return subprocess.run([sys.executable, "-m", "pubify", "convert", str(synthetic_dir / "text_mixed.pdf"), "--out", str(tmp_path / "out"),
                               "--tables", "native", "--no-epubcheck", *extra], capture_output=True, text=True, encoding="utf-8")

    proc = run("--log", str(tmp_path / "run.log"))
    assert proc.returncode in (0, 2)
    assert "native 0/" in proc.stderr and "write took " in proc.stderr and "exit code " in proc.stderr
    text = (tmp_path / "run.log").read_text(encoding="utf-8")
    assert "native 0/" in text and text.splitlines()[-1].split("  ", 1)[1].startswith("exit code ")
    quiet = run("--quiet")
    assert quiet.returncode == proc.returncode and "native" not in quiet.stderr and "execution=" in quiet.stderr
