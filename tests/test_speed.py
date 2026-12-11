"""Pages read by worker processes, and the checks that run side by side (ADR-107):
the book is the same, only sooner."""
from __future__ import annotations

import json
import threading

import pytest

from pubify import convert as cv
from pubify.cache import StageCache
from pubify.preflight import sha256_file

reportlab = pytest.importorskip("reportlab")


@pytest.fixture(scope="module")
def long_pdf(tmp_path_factory):
    from reportlab.pdfgen import canvas

    path = tmp_path_factory.mktemp("speed") / "long.pdf"
    c = canvas.Canvas(str(path), pagesize=(420, 595))
    for n in range(60):
        c.setFont("Helvetica-Bold", 16)
        c.drawString(50, 540, f"Section {n + 1}")
        c.setFont("Helvetica", 10.5)
        for k in range(18):
            c.drawString(50, 510 - 14 * k, f"Line {k + 1} of page {n + 1} says the same plain thing as every other line.")
        c.showPage()
    c.save()
    return path


def _read(pdf, tmp_path, name):
    return cv._native_ir(pdf, sha256_file(pdf), list(range(60)), StageCache(tmp_path / name))


def test_pages_read_by_workers_are_the_pages_read_in_order(long_pdf, tmp_path, monkeypatch):
    monkeypatch.setenv(cv.PAGE_JOBS_ENV, "1")
    assert cv.page_jobs() == 1
    serial = _read(long_pdf, tmp_path, "a")
    monkeypatch.setenv(cv.PAGE_JOBS_ENV, "3")
    monkeypatch.setattr(cv, "WORTH_WORKERS", 0.0)  # these pages are quick: start the workers anyway
    parts = []
    real = cv._read_pages
    monkeypatch.setattr(cv, "_read_pages", lambda *a: (parts.append(p) or (p, r) for p, r in real(*a)))
    parallel = _read(long_pdf, tmp_path, "b")
    assert len(parts) == 5 and sorted(p for part in parts for p in part) == list(range(60))  # a dozen pages a task
    assert json.dumps(parallel, sort_keys=True) == json.dumps(serial, sort_keys=True)
    assert [g["page_index"] for g in parallel["ir"]["pages"]] == list(range(60))


def test_a_machine_where_workers_cannot_start_reads_the_pages_itself(long_pdf, tmp_path, monkeypatch):
    import concurrent.futures

    def no_pool(*a, **kw):
        raise OSError("no processes for you")

    monkeypatch.setenv(cv.PAGE_JOBS_ENV, "1")
    serial = _read(long_pdf, tmp_path, "a")
    monkeypatch.setenv(cv.PAGE_JOBS_ENV, "3")
    monkeypatch.setattr(cv, "WORTH_WORKERS", 0.0)
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", no_pool)
    assert json.dumps(_read(long_pdf, tmp_path, "b"), sort_keys=True) == json.dumps(serial, sort_keys=True)


def test_a_short_job_and_a_batch_worker_start_no_workers(long_pdf, monkeypatch):
    monkeypatch.setenv(cv.PAGE_JOBS_ENV, "4")
    few = list(cv._read_pages(long_pdf, list(range(10)), None, None))
    assert [part for part, _ in few] == [list(range(10))]  # one call, here
    quick = [part for part, _ in cv._read_pages(long_pdf, list(range(60)), None, None)]
    assert quick == [list(range(12)), list(range(12, 60))]  # quick pages: the first dozen timed, the rest here too
    monkeypatch.delenv(cv.PAGE_JOBS_ENV)
    monkeypatch.setattr(cv, "_ignore_interrupts", lambda: None)
    cv._batch_worker()
    assert cv.page_jobs() == 1
    monkeypatch.setenv(cv.PAGE_JOBS_ENV, "nonsense")
    assert 1 <= cv.page_jobs() <= 8


def test_the_review_page_is_made_while_epubcheck_runs(synthetic_dir, tmp_path, monkeypatch):
    seen = {}
    started, release = threading.Event(), threading.Event()

    def slow_check(epub):
        seen["thread"] = threading.current_thread() is threading.main_thread()
        started.set()
        assert release.wait(30)  # held until the review page has been made
        return {"status": "PASS", "errors": 0, "warnings": 0, "fatal": 0, "messages": [], "version": "test"}

    real = cv._review_page

    def review_page(*a, **kw):
        assert started.wait(30)  # EPUBCheck is already running
        seen["review_during_check"] = not release.is_set()
        out = real(*a, **kw)
        release.set()
        return out

    monkeypatch.setattr(cv, "run_epubcheck", slow_check)
    monkeypatch.setattr(cv, "_review_page", review_page)
    cv.convert(synthetic_dir / "text_mixed.pdf", tmp_path / "out", tables="native")
    assert seen == {"thread": False, "review_during_check": True}
    qa = json.loads((tmp_path / "out" / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["epubcheck"]["status"] == "PASS" and qa["roundtrip"]["status"] == "PASS"
    assert (tmp_path / "out" / "review" / "index.html").is_file()
    assert {"epubcheck", "review_page"} <= set(qa["timings"])


def test_two_books_are_converted_at_the_same_time_each_in_its_own_process(synthetic_dir, tmp_path):
    import io
    import os

    from pubify.app.server import ConversionFailed, Library, _convert_apart

    lib = Library(tmp_path / "lib", tables="native", convert_opts={"epubcheck": False}, workers=2)
    ids = []
    for name in ("text_mixed.pdf", "mixed.pdf"):
        data = (synthetic_dir / name).read_bytes()
        ids.append(lib.add(name, io.BytesIO(data), len(data)))
    for book_id in ids:
        lib.enqueue(book_id)
    lib.wait()
    books = {b["id"]: b for b in lib.books()}
    assert [books[i]["state"] for i in ids] == ["done", "done"] and all(books[i]["epub_size"] > 0 for i in ids)
    for book_id in ids:  # each told its stages to the app, which wrote them to the book's log
        log = lib.log(book_id)
        assert "native" in log and "exit code" in log
    assert os.environ.get(cv.PAGE_JOBS_ENV) is None  # the app's own process is left as it was

    heard = []
    with pytest.raises(ConversionFailed) as failed:
        _convert_apart(synthetic_dir / "text_mixed.pdf", tmp_path / "out", {"no_such_option": 1}, lambda *a: heard.append(a), 2)
    assert str(failed.value).startswith("TypeError") and "Traceback" in str(failed.value)


def test_docling_asks_for_threads_and_falls_back_to_the_processor(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pubify import externals
    from pubify.engines import hybrid

    monkeypatch.delenv("TECHBOOK_DOCLING_DEVICE", raising=False)
    monkeypatch.setattr(externals, "config", lambda: {})
    assert externals.docling_device() == "auto"
    monkeypatch.setenv("TECHBOOK_DOCLING_DEVICE", "warp-drive")
    assert externals.docling_device() == "auto"
    monkeypatch.setenv("TECHBOOK_DOCLING_DEVICE", "cuda")

    calls = []

    def fake_run(cmd, work, env, timeout):
        device = cmd[cmd.index("--device") + 1]
        calls.append((device, cmd[cmd.index("--num-threads") + 1], cmd[cmd.index("--page-batch-size") + 1]))
        if device == "cpu":  # the card fails, the processor answers
            out = __import__("pathlib").Path(cmd[cmd.index("--output") + 1])
            out.mkdir(parents=True)
            (out / "subset.json").write_text('{"tables": []}', encoding="utf-8")
        return SimpleNamespace(returncode=0 if device == "cpu" else 1, to_dict=lambda: {"returncode": 0 if device == "cpu" else 1})

    monkeypatch.setattr(hybrid, "run", fake_run)
    monkeypatch.setattr(hybrid, "DOCLING_EXE", tmp_path / "docling.exe")
    monkeypatch.setattr(hybrid, "DOCLING_MODELS", tmp_path / "models")
    monkeypatch.setattr(hybrid, "build_env", lambda *a, **kw: {})
    from pubify.cache import StageCache as Cache
    doc, record = hybrid.run_docling(__import__("pathlib").Path(__file__).parent / "fixtures" / "synthetic" / "text_mixed.pdf", "0" * 64, [0], Cache(tmp_path / "cache"))
    assert doc == {"tables": []} and [c[0] for c in calls] == ["cuda", "cpu"]
    assert int(calls[0][1]) >= 1 and calls[0][2] == str(hybrid.PAGE_BATCH)
    assert record["device"] == "cpu" and record["device_asked"] == "cuda"
