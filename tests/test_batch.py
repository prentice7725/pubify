"""FR-021 batch UX (TR-M2-BATCH): folder input, cancellation and the status file."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from techbook import convert as C
from techbook import exitcodes, schemas
from techbook.convert import BatchInputError, convert_batch, find_pdfs


def _status(out):
    return json.loads((out / "batch-status.json").read_text(encoding="utf-8"))


def _tree(root, names):
    for name in names:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4\n")
    return root


def test_folder_stands_for_the_pdfs_inside_it(tmp_path):
    root = _tree(tmp_path / "in", ["b.pdf", "A.PDF", "notes.txt", "z.pdf", "sub/c.pdf", "sub/deeper/d.pdf"])
    names = lambda ps: [p.relative_to(root).as_posix() for p in ps]  # noqa: E731
    assert names(find_pdfs([root])) == ["A.PDF", "b.pdf", "z.pdf"]
    # name order by path: a subfolder's books sit where its name sorts
    assert names(find_pdfs([root], recursive=True)) == ["A.PDF", "b.pdf", "sub/c.pdf", "sub/deeper/d.pdf", "z.pdf"]
    # a file named on its own and again through its folder is converted once, at its first place
    assert names(find_pdfs([root / "sub" / "c.pdf", root, root / "b.pdf"])) == ["sub/c.pdf", "A.PDF", "b.pdf", "z.pdf"]


def test_folder_without_pdf_is_an_input_error(tmp_path):
    from techbook.cli import main

    empty = _tree(tmp_path / "empty", ["readme.txt", "sub/x.pdf"])
    with pytest.raises(BatchInputError):
        find_pdfs([empty])
    assert find_pdfs([empty], recursive=True) == [empty / "sub" / "x.pdf"]
    assert main(["convert-batch", str(empty), "--out-dir", str(tmp_path / "out")]) == exitcodes.INPUT_FAILURE
    assert not (tmp_path / "out").exists()  # refused before any book starts


def test_status_file_follows_the_schema_and_shows_progress(synthetic_dir, tmp_path):
    out = tmp_path / "books"
    lines = []
    pdfs = [synthetic_dir / "text_mixed.pdf", synthetic_dir / "not_a_pdf.pdf"]
    code = convert_batch(pdfs, out, progress=lines.append, tables="native", epubcheck=False)
    st = _status(out)
    assert schemas.errors("batch-status", st) == []
    assert code == exitcodes.INPUT_FAILURE and st["state"] == "finished" and "finished_at" in st
    assert st["counts"] == {"pending": 0, "running": 0, "done": 1, "skipped": 0, "kept_pdf": 0, "failed": 1, "cancelled": 0}
    assert [b["path"] for b in st["books"]] == [str(p) for p in pdfs]
    assert all(b["started_at"] <= b["finished_at"] for b in st["books"])
    assert lines[0] == "[1/2] text_mixed.pdf: running"
    assert lines[1].startswith("[1/2] text_mixed.pdf: done ") and lines[1].endswith("exit=2")
    assert lines[2] == "[2/2] not_a_pdf.pdf: running" and lines[3].startswith("[2/2] not_a_pdf.pdf: failed")


def test_status_while_a_batch_runs(synthetic_dir, tmp_path, monkeypatch):
    """The file is rewritten when a book starts: a reader sees it running."""
    out = tmp_path / "books"
    seen = []
    real = C._batch_book

    def spy(pdf, out_root, resume, opts):
        seen.append(_status(out))
        return real(pdf, out_root, resume, opts)

    monkeypatch.setattr(C, "_batch_book", spy)
    convert_batch([synthetic_dir / "text_mixed.pdf", synthetic_dir / "mixed.pdf"], out, tables="native", epubcheck=False)
    assert [b["status"] for b in seen[1]["books"]] == ["done", "running"]
    assert seen[1]["state"] == "running" and seen[1]["counts"]["running"] == 1
    assert schemas.errors("batch-status", seen[1]) == []


def test_status_after_cancel_and_resume(synthetic_dir, tmp_path, monkeypatch):
    """Ctrl+C during the second book: it and the third are cancelled, the batch returns
    130 and keeps its status; --resume converts only what did not finish."""
    out = tmp_path / "books"
    third = tmp_path / "third.pdf"
    third.write_bytes((synthetic_dir / "text_mixed.pdf").read_bytes() + b"\n% another book\n")
    pdfs = [synthetic_dir / "text_mixed.pdf", synthetic_dir / "mixed.pdf", third]
    real = C._batch_book
    calls = []

    def interrupted(pdf, out_root, resume, opts):
        calls.append(pdf.name)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(pdf, out_root, resume, opts)

    monkeypatch.setattr(C, "_batch_book", interrupted)
    assert convert_batch(pdfs, out, tables="native", epubcheck=False) == exitcodes.CANCELLED
    st = _status(out)
    assert schemas.errors("batch-status", st) == []
    assert st["state"] == "cancelled"
    assert [(b["status"], b["exit_code"]) for b in st["books"]] == [("done", 2), ("cancelled", 130), ("cancelled", 130)]
    assert "started_at" in st["books"][1] and "started_at" not in st["books"][2]
    monkeypatch.setattr(C, "_batch_book", real)
    assert convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False) == 2
    assert [b["status"] for b in _status(out)["books"]] == ["skipped", "done", "done"]


def test_status_book_stopped_half_way_is_converted_again(synthetic_dir, tmp_path):
    """A folder without run-status.json (copying stopped, or the conversion stopped
    after the old one was removed) never counts as finished."""
    out = tmp_path / "books"
    pdfs = [synthetic_dir / "text_mixed.pdf"]
    convert_batch(pdfs, out, tables="native", epubcheck=False)
    book = out / _status(out)["books"][0]["output"]
    (book / "run-status.json").unlink()
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False)
    assert _status(out)["books"][0]["status"] == "done"
    assert (book / "run-status.json").exists()
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False)
    assert _status(out)["books"][0]["status"] == "skipped"


def test_status_book_interrupted_while_replaced_is_converted_again(synthetic_dir, tmp_path, monkeypatch):
    """Ctrl+C while a finished book's folder is being replaced (part of the old output
    already gone): its old run-status.json must not make --resume skip it."""
    out = tmp_path / "books"
    pdfs = [synthetic_dir / "text_mixed.pdf"]
    convert_batch(pdfs, out, tables="native", epubcheck=False)
    book = out / _status(out)["books"][0]["output"]
    real = C.convert

    def interrupted(pdf, out_dir, **opts):
        (Path(out_dir) / "content.json").unlink()
        raise KeyboardInterrupt

    monkeypatch.setattr(C, "convert", interrupted)
    assert convert_batch(pdfs, out, tables="native", epubcheck=False) == exitcodes.CANCELLED
    monkeypatch.setattr(C, "convert", real)
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False)
    assert _status(out)["books"][0]["status"] == "done" and (book / "content.json").exists()


def test_status_publish_copies_run_status_last(tmp_path, monkeypatch):
    staging, out = tmp_path / "staging", tmp_path / "out"
    (staging / "review").mkdir(parents=True)
    for name in ("a.epub", "content.json", "qa-report.json", "run-status.json", "review/index.html"):
        (staging / name).write_text(name, encoding="utf-8")
    real_copytree = C.shutil.copytree
    seen = []

    def stop_after_tree(src, dst, *a, **k):
        real_copytree(src, dst, *a, **k)
        seen.append(sorted(p.name for p in Path(dst).rglob("*")))  # what an interruption here would leave

    monkeypatch.setattr(C.shutil, "copytree", stop_after_tree)
    C._publish(staging, out)
    outer = seen[-1]  # copytree calls itself for subfolders; the outer call ends last
    assert "run-status.json" not in outer and "content.json" in outer
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == sorted(
        ["a.epub", "content.json", "qa-report.json", "run-status.json", "review/index.html"])


def test_engine_process_does_not_outlive_ctrl_c(tmp_path, monkeypatch):
    """An engine run in its own process (Docling) is killed when Ctrl+C stops the batch."""
    import sys

    import psutil

    from techbook import isolation

    started = []
    real_popen = isolation.subprocess.Popen

    class Remember(real_popen):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            started.append(self.pid)

    def interrupt(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(isolation.subprocess, "Popen", Remember)
    monkeypatch.setattr(isolation.time, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        isolation.run([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, dict(__import__("os").environ), timeout=120)
    assert started
    assert not psutil.pid_exists(started[0]) or psutil.Process(started[0]).status() == psutil.STATUS_ZOMBIE


def test_a_batch_reads_scans_when_asked_and_resume_knows_the_difference(tmp_path, monkeypatch):
    from tests.test_ocr import TEXT, _fake_reader, _scan

    _fake_reader(monkeypatch, TEXT)
    pdfs, out = [_scan(tmp_path / "scan.pdf")], tmp_path / "books"
    convert_batch(pdfs, out, tables="native", epubcheck=False, ocr="ko")
    book = out / _status(out)["books"][0]["output"]
    qa = json.loads((book / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["ocr"]["language"] == "ko" and [p["page_index"] for p in qa["ocr"]["pages"]] == [0]
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False, ocr="ko")
    assert _status(out)["books"][0]["status"] == "skipped"
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False)  # other settings: converted again, as pictures
    assert _status(out)["books"][0]["status"] == "done"
    assert json.loads((book / "qa-report.json").read_text(encoding="utf-8")).get("ocr") is None


def test_the_batch_command_takes_the_ocr_language():
    from techbook.cli import build_parser

    assert build_parser().parse_args(["convert-batch", "books", "--out-dir", "out", "--ocr", "ja"]).ocr == "ja"
    assert build_parser().parse_args(["convert-batch", "books", "--out-dir", "out"]).ocr is None
