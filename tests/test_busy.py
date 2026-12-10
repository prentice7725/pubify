"""A book's corrections have one writer at a time, and a damaged cache entry is a miss."""
from __future__ import annotations

import json

import psutil
import pytest

from techbook.cache import StageCache
from techbook.review import busy
from tests.test_review import _req, book, server  # noqa: F401 - fixtures


def test_a_damaged_cache_entry_is_a_miss_and_is_replaced(tmp_path):
    # a cut entry stopped every later conversion of the book at the same place
    cache = StageCache(tmp_path)
    key = cache.key(page=1)
    cache.put("native", key, {"blocks": list(range(40))})
    path = cache._path("native", key)
    path.write_text(path.read_text(encoding="utf-8")[:17], encoding="utf-8")
    assert cache.get("native", key) is None and cache.unreadable == 1 and cache.hits == 0
    cache.put("native", key, {"blocks": [1]})
    assert cache.get("native", key) == {"blocks": [1]}
    path.write_bytes(b"\xff\xfe\x00")  # not text at all
    assert cache.get("native", key) is None


def test_a_book_is_held_once_and_a_hold_left_by_a_dead_process_is_none(tmp_path):
    book_dir = tmp_path / "book"
    with busy.hold(book_dir, "model review"):
        assert busy.holder(book_dir) == "model review"
        with pytest.raises(busy.Busy, match="model review"):
            with busy.hold(book_dir, "rebuild"):
                pass
        assert busy.holder(book_dir) == "model review"  # the refused one did not take it away
    assert busy.holder(book_dir) is None and not (tmp_path / "book.busy").exists()
    gone = next(p for p in range(400000, 500000) if not psutil.pid_exists(p))
    (tmp_path / "book.busy").write_text(json.dumps({"pid": gone, "by": "model review", "since": 0}), encoding="utf-8")
    assert busy.holder(book_dir) is None
    with busy.hold(book_dir, "rebuild"):
        assert busy.holder(book_dir) == "rebuild"


def test_the_review_page_saves_no_correction_while_a_model_review_has_the_book(server):  # noqa: F811
    # the model review wrote back the corrections it had read (or put back what it found
    # when it was stopped), and one saved from the page in between was gone
    app, port = server
    data = json.loads(_req(port, "GET", "/api/book")[2])
    para = next(b for b in data["blocks"] if b["kind"] == "paragraph" and b["editable"])
    edit = {"action": "replace_text", "block_id": para["id"], "text": "고친 문장."}
    assert _req(port, "POST", "/api/overrides", edit, token=app.token)[0] == 200
    kept = app.overrides_path.read_bytes()
    with busy.hold(app.book_dir, "model review"):
        status, _, raw = _req(port, "POST", "/api/overrides", {**edit, "text": "또 고친 문장."}, token=app.token)
        assert status != 200 and "model review" in raw.decode("utf-8")
        ov = json.loads(kept)["overrides"][0]["id"]
        assert _req(port, "POST", f"/api/overrides/{ov}/delete", {}, token=app.token)[0] != 200
        assert app.overrides_path.read_bytes() == kept
        app.rebuild(wait=True)
        assert app.status["state"] == "failed" and "model review" in app.status["message"]
    assert _req(port, "POST", "/api/overrides", {**edit, "text": "또 고친 문장."}, token=app.token)[0] == 200
    app.rebuild(wait=True)
    assert app.status["state"] == "done", app.status
    assert busy.holder(app.book_dir) is None
