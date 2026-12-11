"""A model review of the whole book: part by part, stopped and gone on with (ADR-103)."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from pubify.app.server import Library
from pubify.convert import convert
from pubify.review import model


@pytest.fixture()
def book(synthetic_dir, tmp_path):
    pdf = synthetic_dir / "text_mixed.pdf"
    out = tmp_path / "book"
    convert(pdf, out, epubcheck=False, tables="native")
    return out, pdf


def _reviewer(calls, stop_at=None, error=model.ReviewCancelled("the review was cancelled")):
    """Stands for ``review_book``: one accepted correction a page, written to the book's
    corrections file as the real one does; the ``stop_at``-th call stops after writing."""
    def review_book(book, pdf, work, pages=None, recheck=True, base=None, cache=None, progress=None, run=None, cancel=None, **_):
        calls.append(list(pages))
        saved = book.with_name(book.name + ".overrides.json")
        prior = json.loads(saved.read_text(encoding="utf-8"))["overrides"] if saved.is_file() else []
        assert (base is None) == (not saved.is_file())
        progress("model", len(pages))
        saved.write_text(json.dumps({"overrides": prior + [{"id": f"m-{len(prior) + 1}"}]}), encoding="utf-8")
        if stop_at is not None and len(calls) == stop_at:
            raise error
        return {"accepted": [{"id": f"m-{len(prior) + 1}", "action": "merge"}], "rejected": [], "unresolved": [{"page": pages[0]}],
                "withdrawn": [], "rechecked": list(pages), "pages": list(pages), "build": {"exit_code": 2}}
    return review_book


def _ids(book):
    saved = book.with_name(book.name + ".overrides.json")
    return [o["id"] for o in json.loads(saved.read_text(encoding="utf-8"))["overrides"]] if saved.is_file() else []


def test_the_whole_book_is_reviewed_part_by_part(book, tmp_path, monkeypatch):
    out, pdf = book
    every = sorted(p["page_index"] for p in json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]["pages"])
    assert len(every) >= 2
    assert model.whole_state(out) is None
    calls, told = [], []
    monkeypatch.setattr(model, "MAX_PAGES", 1)
    monkeypatch.setattr(model, "review_book", _reviewer(calls))
    r = model.review_whole(out, pdf, tmp_path / "work", progress=lambda phase, n, at: told.append((phase, n, dict(at))))
    assert calls == [[p] for p in every]  # each page once, a part at a time
    assert told[0] == ("model", 1, {"part": 1, "parts": len(every), "done": 0, "total": len(every)})
    assert told[-1][2] == {"part": len(every), "parts": len(every), "done": len(every) - 1, "total": len(every)}
    assert r["pages"] == every and len(r["accepted"]) == len(r["unresolved"]) == len(every) and r["rechecked"] == every
    assert r["whole"]["complete"] is True and "stopped" not in r["whole"]
    assert json.loads((out / "model-review.json").read_text(encoding="utf-8")) == r
    assert model.whole_state(out) == {"total": len(every), "done": len(every), "complete": True, "stopped": None}
    assert _ids(out) == [f"m-{k}" for k in range(1, len(every) + 1)]  # each part stood on the corrections of the one before

    # a finished review starts from the first page when asked again
    calls.clear()
    model.review_whole(out, pdf, tmp_path / "work")
    assert calls == [[p] for p in every]


def test_a_part_that_stops_keeps_the_parts_before_it_and_the_next_run_goes_on(book, tmp_path, monkeypatch):
    out, pdf = book
    every = sorted(p["page_index"] for p in json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]["pages"])
    calls = []
    monkeypatch.setattr(model, "MAX_PAGES", 1)
    monkeypatch.setattr(model, "review_book", _reviewer(calls, stop_at=2))
    r = model.review_whole(out, pdf, tmp_path / "work")
    assert calls == [[every[0]], [every[1]]]
    assert r["pages"] == [every[0]] and r["whole"]["complete"] is False and r["whole"]["stopped"] == "cancelled"
    assert _ids(out) == ["m-1"]  # what the stopped part wrote is taken back; the first part's correction stays
    assert model.whole_state(out) == {"total": len(every), "done": 1, "complete": False, "stopped": "cancelled"}

    # a part that fails is told why, and nothing of it stays either
    calls.clear()
    monkeypatch.setattr(model, "review_book", _reviewer(calls, stop_at=1, error=model.ModelReviewError("the phone screenshots failed")))
    r = model.review_whole(out, pdf, tmp_path / "work")
    assert calls == [[every[1]]] and r["pages"] == [every[0]] and r["whole"]["stopped"] == "the phone screenshots failed"
    assert _ids(out) == ["m-1"]

    # going on: only the pages not yet reviewed
    calls.clear()
    monkeypatch.setattr(model, "review_book", _reviewer(calls))
    r = model.review_whole(out, pdf, tmp_path / "work")
    assert calls == [[p] for p in every[1:]] and r["pages"] == every and r["whole"]["complete"] is True
    assert len(r["accepted"]) == len(every)

    # a cancel that is already set stops before the first part; restart reviews every page again
    calls.clear()
    stop = threading.Event()
    stop.set()
    r = model.review_whole(out, pdf, tmp_path / "work", cancel=stop, restart=True)
    assert calls == [] and r["pages"] == [] and r["whole"]["stopped"] == "cancelled"
    r = model.review_whole(out, pdf, tmp_path / "work", restart=True)
    assert calls == [[p] for p in every] and r["whole"]["complete"] is True

    # an error that is not the review's own is not swallowed, and the corrections file is still put back
    before = _ids(out)
    monkeypatch.setattr(model, "review_book", _reviewer([], stop_at=1, error=KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        model.review_whole(out, pdf, tmp_path / "work", restart=True)
    assert _ids(out) == before


def test_the_app_reviews_a_whole_book_and_tells_how_far_it_is(synthetic_dir, tmp_path, monkeypatch):
    from pubify import externals

    lib = Library(tmp_path / "lib", tables="native", convert_opts={"epubcheck": False})
    data = (synthetic_dir / "text_mixed.pdf").read_bytes()
    book_id = lib.add("book.pdf", io.BytesIO(data), len(data))
    lib.enqueue(book_id)
    lib.wait()
    done = lib.books()[0]
    assert done["page_count"] >= 2 and done["whole_review"] is None
    monkeypatch.setattr(externals, "claude", lambda: Path("claude"))
    monkeypatch.setattr(model, "MAX_PAGES", 1)

    seen, calls = [], []
    fake = _reviewer(calls, stop_at=2)

    def watched(*args, **kwargs):
        seen.append({k: lib.books()[0].get(k) for k in ("state", "kind", "phase", "whole")})
        return fake(*args, **kwargs)

    monkeypatch.setattr(model, "review_book", watched)
    job = lib.enqueue_model_review(book_id, whole=True, page_list="not even read")
    assert job["options"]["whole"] is True and job["options"]["page_list"] is None
    lib.wait()
    assert seen[1]["state"] == "running" and seen[1]["kind"] == "review"
    assert seen[1]["whole"] == {"part": 1, "parts": done["page_count"], "done": 0, "total": done["page_count"]}  # as told for the part before
    book = lib.books()[0]
    assert book["state"] == "done" and "model_review_error" not in book
    assert book["whole_review"] == {"total": done["page_count"], "done": 1, "complete": False, "stopped": "cancelled"}
    assert book["model_review"]["accepted"] == 1 and book["model_review"]["pages"] == 1

    monkeypatch.setattr(model, "review_book", _reviewer(calls))
    lib.enqueue_model_review(book_id, whole=True)
    lib.wait()
    book = lib.books()[0]
    assert book["whole_review"]["complete"] is True and book["whole_review"]["done"] == done["page_count"]
    assert book["model_review"]["accepted"] == done["page_count"]
    assert not (lib.root / book_id / "out.busy").exists()


def test_the_command_takes_all_without_pages(book):
    out, pdf = book
    proc = subprocess.run([sys.executable, "-m", "pubify", "model-review", "run", str(out), str(pdf), "--all", "--pages", "1"],
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 3 and "--all reviews every page" in proc.stderr
