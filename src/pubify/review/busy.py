"""One writer at a time for a book's corrections file and its rebuild.

A model review reads the corrections, rebuilds the book for minutes and writes them
back, and puts back what it found if it is stopped; a correction saved from the review
page in that time was lost. Whoever does one of these holds ``<book>.busy`` (a file
beside the book folder, holding the process and what it is doing) and the other is
refused while the holder lives. A file left by a process that is gone is no hold.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

import psutil

FRESH = 5.0  # seconds a file that cannot be read yet is taken for one being written


class Busy(Exception):
    """The book is held; ``by`` says what holds it."""

    def __init__(self, by: str):
        super().__init__(f"the book is in use ({by}); try again when that is done")
        self.by = by


def _path(book: Path) -> Path:
    return book.with_name(book.name + ".busy")


def holder(book: Path) -> str | None:
    """What holds the book now, or None."""
    path = _path(book)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return str(doc["by"]) if psutil.pid_exists(int(doc["pid"])) else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        try:
            return "another run" if time.time() - path.stat().st_mtime < FRESH else None
        except OSError:
            return None


@contextlib.contextmanager
def hold(book: Path, by: str):
    """Hold the book while the block runs; ``Busy`` if it is held already."""
    path = _path(book)
    for attempt in (0, 1):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            held = holder(book)
            if held is not None or attempt:
                raise Busy(held or "another run") from None
            path.unlink(missing_ok=True)  # left by a process that is gone
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "by": by, "since": time.time()}, f)
        yield
    finally:
        path.unlink(missing_ok=True)
