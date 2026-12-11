"""What a conversion is doing right now (ADR-102).

The stages of ``convert`` call ``report(stage, done, total)``; whoever started the
conversion listens with ``listen(fn)``. Nobody listening costs nothing, and a listener
that fails never stops a conversion. The listener is kept per thread of control
(a context variable), so two books converted in two threads do not hear each other.

``Log`` is a listener that writes the lines of one run to a file and, when asked, to
the console: a line when a stage starts, pages at most every few seconds, the time
each stage took, and the traceback of a run that failed.
"""
from __future__ import annotations

import time
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Callable, Iterator

# in the order a conversion goes through them
STAGES = ("preflight", "native", "tables", "structure", "preserve", "render", "write", "epubcheck", "roundtrip")
UNITS = {"native": "pages", "tables": "pages", "render": "chapters"}

Listener = Callable[[str, "int | None", "int | None"], None]
_listener: ContextVar[Listener | None] = ContextVar("pubify_progress", default=None)


@contextmanager
def listen(fn: Listener | None) -> Iterator[None]:
    token = _listener.set(fn)
    try:
        yield
    finally:
        _listener.reset(token)


def report(stage: str, done: int | None = None, total: int | None = None) -> None:
    fn = _listener.get()
    if fn is None:
        return
    try:
        fn(stage, done, total)
    except Exception:  # noqa: BLE001 - telling how far it is must not stop the conversion
        pass


def describe(stage: str, done: int | None = None, total: int | None = None) -> str:
    """``native 120/456 pages``, ``tables 14 pages``, ``write``."""
    unit = UNITS.get(stage, "")
    if total and done is not None:
        return f"{stage} {done}/{total} {unit}".rstrip()
    if total:
        return f"{stage} {total} {unit}".rstrip()
    return stage


class Log:
    """The lines of one run. ``path`` is written from the start (an earlier run's log is
    replaced) and can be read while the run goes on; ``echo`` (e.g. ``print``) gets the
    same lines without the date, after ``label``."""

    def __init__(self, path: Path | None = None, echo: Callable[[str], None] | None = None, label: str = "", every: float = 5.0):
        self.path, self.echo, self.label, self.every = path, echo, label, every
        self.stage: str | None = None
        self.t0 = self.stage_t0 = self.last = time.monotonic()
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")

    def line(self, text: str) -> None:
        if self.path is not None:
            try:
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text}\n")
            except OSError:
                pass
        if self.echo is not None:
            self.echo(f"{time.strftime('%H:%M:%S')}  {self.label + ': ' if self.label else ''}{text}")

    def _close_stage(self) -> None:
        if self.stage is not None:
            self.line(f"{self.stage} took {time.monotonic() - self.stage_t0:.1f}s")

    def __call__(self, stage: str, done: int | None = None, total: int | None = None) -> None:
        now = time.monotonic()
        if stage != self.stage:
            self._close_stage()
            self.stage, self.stage_t0, self.last = stage, now, now
            self.line(describe(stage, done, total))
        elif now - self.last >= self.every or (total and done == total):
            self.last = now
            self.line(describe(stage, done, total))

    def finish(self, text: str) -> None:
        self._close_stage()
        self.stage = None
        self.line(f"{text} (total {time.monotonic() - self.t0:.1f}s)")

    def failed(self, exc: BaseException) -> None:
        self._close_stage()
        self.stage = None
        self.line(f"FAILED after {time.monotonic() - self.t0:.1f}s: {type(exc).__name__}: {exc}")
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
        if self.path is not None:
            try:
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(tb + "\n")
            except OSError:
                pass
        if self.echo is not None:
            self.echo(tb)
