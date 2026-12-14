"""Converter app: a local page to drop PDFs on and take EPUBs away (ADR-059).

127.0.0.1 only, standard library only, like the review server. Routes (no file path
ever comes from a request; books are addressed by an id made from the PDF's hash):

* ``GET /``                          the page
* ``GET /api/state``                 the library's books, the queue, the optional tools
* ``GET /api/books/<id>/epub``       the book's EPUB, as a download
* ``GET /read/<id>``                 the phone viewer of the book's EPUB (ADR-106)
* ``GET /api/books/<id>/reading``    what the viewer shows: documents in order, contents, source pages
* ``GET /book/<id>/<member>``        a file of the EPUB (no script runs in it)
* ``GET /api/books/<id>/source/<n>.jpg``  page ``n`` of the book's PDF, shown beside the viewer's screen (ADR-121)
* ``POST /api/upload``               the PDF as the raw body, its name in ``X-File-Name`` (token)
* ``POST /api/books/<id>/convert``   queue a conversion: profile, tables, ocr, force (token)
* ``POST /api/books/<id>/review``    start a review server for the book; its URL (token)
* ``POST /api/books/<id>/cancel``    take the book's job off the queue, or stop its model review (token; ADR-092)
* ``POST /api/books/<id>/remove``    take the book out of the library: its PDF, its EPUB, its corrections (token; ADR-126)
* ``POST /api/books/<id>/model-review``  queue a model review of the book: pages (a count) or page_list ("33, 365-369"), recheck (token; ADR-084, ADR-089)

A book lives in ``<library>/<id>/``: the PDF under its own (cleaned) name, ``book.json``
(name, time added) and the conversion in ``out/``. With one worker (the default of
``Library``) conversions run one at a time in this process; ``pubify app`` starts two,
and then each conversion runs in a process of its own (ADR-108). Model reviews run one
at a time.
"""
from __future__ import annotations

import html
import json
import queue
import re
import secrets
import shutil
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

from pubify.app import reading
from pubify.app.page import PAGE_HTML
from pubify.app.viewer import VIEWER_HTML
from pubify.engines import ocr as ocr_engine

MAX_UPLOAD = 2 << 30  # 2 GiB
MAX_BODY = 1 << 16
_ID = r"([0-9a-f]{16})"
_EPUB = re.compile(rf"^/api/books/{_ID}/epub$")
_READ = re.compile(rf"^/read/{_ID}$")
_READING = re.compile(rf"^/api/books/{_ID}/reading$")
_MEMBER = re.compile(rf"^/book/{_ID}/(.+)$")
_SOURCE = re.compile(rf"^/api/books/{_ID}/source/(\d{{1,5}})\.jpg$")
SOURCE_WIDTH = 1100  # pixels: a source page shown beside the phone screen (ADR-121)
_LOG = re.compile(rf"^/api/books/{_ID}/log$")
_CONVERT = re.compile(rf"^/api/books/{_ID}/convert$")
_REVIEW = re.compile(rf"^/api/books/{_ID}/review$")
_MODEL_REVIEW = re.compile(rf"^/api/books/{_ID}/model-review$")
_CANCEL = re.compile(rf"^/api/books/{_ID}/cancel$")
_REMOVE = re.compile(rf"^/api/books/{_ID}/remove$")
REMOVED = ".removed-"  # a book's folder on its way out of the library
REVIEW_PAGES = (4, 60)  # shown to the reviewer in bundles of 15 (review.model.BATCH)
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class AppError(Exception):
    pass


def default_library() -> Path:
    return Path.home() / "TechBook"


def clean_name(name: str) -> str:
    """A file name from the browser, safe as a name in the book's folder: no folders,
    no characters Windows refuses, at most 120 characters, ending in .pdf."""
    base = re.split(r"[\\/]", name or "")[-1]
    stem = base[:-4] if base.lower().endswith(".pdf") else base
    stem = _BAD_NAME.sub("_", stem).strip(" .")[:120].strip(" .")
    if not stem or stem.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        stem = f"book-{stem}" if stem else "book"
    return stem + ".pdf"


LOG_NAME = "convert.log"  # in the book's folder, beside out/ (which a conversion replaces as a whole)


class Library:
    """The books on disk and the conversion queue."""

    def __init__(self, root: Path, tables: str | None = None, convert_opts: dict | None = None, workers: int = 1):
        from pubify import externals

        self.workers = max(1, int(workers))
        self.reviewing = threading.Lock()  # one model review at a time
        self.convert_opts = convert_opts or {}
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.cache = self.root / ".cache"
        self.tables = tables or ("hybrid" if externals.is_file(externals.docling()) else "native")
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}  # id -> {"state": queued|running|failed, ...}
        self.queue: queue.Queue[str] = queue.Queue()
        self.reviews: dict[str, str] = {}
        self.review_servers: dict[str, object] = {}  # id -> the review server behind that URL
        self.sources: dict[tuple[str, int], bytes] = {}  # (id, page) -> the source page as shown in the viewer
        self.review_errors: dict[str, str] = {}  # id -> why the last model review stopped
        self.cancels: dict[str, threading.Event] = {}  # id -> set to stop the model review that runs
        self.echo = None  # gets the lines of a conversion's log (``serve`` prints them)
        for left in self.root.glob(REMOVED + "*"):  # a removal that a file in use cut short
            shutil.rmtree(left, ignore_errors=True)
        for _ in range(self.workers):
            threading.Thread(target=self._worker, daemon=True).start()

    # ------------------------------------------------------------------ books

    def _dir(self, book_id: str) -> Path:
        d = self.root / book_id
        if not (d / "book.json").is_file():
            raise AppError("no such book")
        return d

    def _meta(self, d: Path) -> dict:
        return json.loads((d / "book.json").read_text(encoding="utf-8"))

    def pdf(self, book_id: str) -> Path:
        d = self._dir(book_id)
        return d / self._meta(d)["file"]

    def source_page(self, book_id: str, index: int) -> bytes:
        """Page ``index`` of the book's PDF as a JPEG, for the viewer to show beside the
        EPUB (ADR-121). The last few are kept: turning back does not render again."""
        import io

        import pypdfium2 as pdfium

        key = (book_id, index)
        with self.lock:
            if key in self.sources:
                return self.sources[key]
        pdf = pdfium.PdfDocument(str(self.pdf(book_id)))
        try:
            if not 0 <= index < len(pdf):
                raise AppError("no such page")
            page = pdf[index]
            img = page.render(scale=min(3.0, SOURCE_WIDTH / max(1.0, page.get_width()))).to_pil().convert("RGB")
        finally:
            pdf.close()
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82)
        data = buf.getvalue()
        with self.lock:
            self.sources[key] = data
            while len(self.sources) > 12:
                self.sources.pop(next(iter(self.sources)))
        return data

    def add(self, name: str, stream, length: int) -> str:
        """Store an uploaded PDF; the same PDF again gives the same book."""
        import hashlib

        if length <= 0 or length > MAX_UPLOAD:
            raise AppError("the file is empty or larger than 2 GB")
        tmp = self.root / f".upload-{secrets.token_hex(6)}"
        digest, left = hashlib.sha256(), length
        try:
            with tmp.open("wb") as fh:
                head = b""
                while left:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        raise AppError("the upload was cut off")
                    if len(head) < 5:
                        head += chunk[:5]
                    digest.update(chunk)
                    fh.write(chunk)
                    left -= len(chunk)
            if not head.startswith(b"%PDF-"):
                raise AppError("this is not a PDF")
            book_id = digest.hexdigest()[:16]
            d = self.root / book_id
            if (d / "book.json").is_file():
                return book_id
            d.mkdir(exist_ok=True)
            file = clean_name(name)
            tmp.replace(d / file)
            (d / "book.json").write_text(json.dumps({"name": name[:300], "file": file, "added": time.time()}, ensure_ascii=False),
                                         encoding="utf-8")
            return book_id
        finally:
            tmp.unlink(missing_ok=True)

    def books(self) -> list[dict]:
        out = []
        for d in self.root.iterdir():
            if d.name.startswith(".") or not (d / "book.json").is_file():
                continue
            meta = self._meta(d)
            book = {"id": d.name, "name": meta["name"], "added": meta["added"]}
            with self.lock:
                job = dict(self.jobs.get(d.name) or {})
            book.update(job or self._result(d))
            book["log"] = (d / LOG_NAME).is_file()
            if not job and d.name in self.review_errors:
                book["model_review_error"] = self.review_errors[d.name]
            out.append(book)
        return sorted(out, key=lambda b: -b["added"])

    def _result(self, d: Path) -> dict:
        """What the last conversion left in ``out/``."""
        out = d / "out"
        kept = out / "kept-pdf.json"
        if kept.is_file():
            return {"state": "kept", "message": json.loads(kept.read_text(encoding="utf-8")).get("message", "")}
        status_file = out / "run-status.json"
        if not status_file.is_file():
            return {"state": "new"}
        status = json.loads(status_file.read_text(encoding="utf-8"))
        if status["execution"]["status"] == "FAILED":
            return {"state": "failed", "message": "the PDF could not be converted"}
        try:
            qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            qa = {}
        from pubify.convert import epub_path

        epub = epub_path(out)
        try:
            mr = json.loads((out / "model-review.json").read_text(encoding="utf-8"))
            reviewed = {k: len(mr.get(k) or []) for k in ("accepted", "rejected", "unresolved", "withdrawn", "pages", "rechecked")}
            unchecked = mr.get("recheck_error")  # the corrections are in the book without their second look
        except (OSError, ValueError):
            reviewed = unchecked = None
        from pubify.review.model import whole_state

        return {"state": "done", "page_count": len(qa.get("pages") or []), "whole_review": whole_state(out), "model_review": reviewed, **({"model_review_unchecked": str(unchecked)} if unchecked else {}), "conformance": status["conformance"]["status"], "epub": epub.name if epub.is_file() else None,
                "epub_size": epub.stat().st_size if epub.is_file() else 0,
                "pages": [i + 1 for i in (qa.get("preservation") or {}).get("pages") or []],
                "corrections": len(qa.get("overrides_applied") or []), "corrections_held": len(qa.get("overrides_held") or []),
                "check_failed": status.get("exit_code") == 4}

    def log(self, book_id: str) -> str:
        """The log of the book's last conversion (ADR-102), also while it runs."""
        try:
            return (self._dir(book_id) / LOG_NAME).read_text(encoding="utf-8")
        except OSError:
            raise AppError("this book has no log yet") from None

    def epub(self, book_id: str) -> tuple[Path, str]:
        from pubify.convert import epub_path

        d = self._dir(book_id)
        epub = epub_path(d / "out")
        if not epub.is_file():
            raise AppError("this book has no EPUB yet")
        return epub, Path(self._meta(d)["file"]).stem + ".epub"

    # ------------------------------------------------------------------ jobs

    def enqueue(self, book_id: str, profile: str = "default", tables: str | None = None, force: bool = False,
                ocr: str | None = None) -> dict:
        self._dir(book_id)
        if profile not in ("default", "compact"):
            raise AppError("profile must be default or compact")
        if tables not in (None, "hybrid", "native"):
            raise AppError("tables must be hybrid or native")
        if ocr not in (None, *ocr_engine.LANGUAGES):
            raise AppError("ocr must be one of " + ", ".join(ocr_engine.LANGUAGES))
        with self.lock:
            if self.jobs.get(book_id, {}).get("state") in ("queued", "running"):
                return self.jobs[book_id]
            self.jobs[book_id] = {"state": "queued", "options": {"profile": profile, "tables": tables or self.tables, "force": bool(force), "ocr": ocr}}
            job = self.jobs[book_id]
            self.review_errors.pop(book_id, None)
        self.queue.put(book_id)
        return job

    def enqueue_model_review(self, book_id: str, pages: int = 12, page_list: str | None = None, recheck: bool = True,
                             whole: bool = False, restart: bool = False) -> dict:
        """Queue a model review of a converted book (ADR-084, ADR-089): the reviewer
        model, run through Claude Code on this computer, compares pages with the source
        and its corrections are applied to the book. The pages are ``pages`` ones picked
        here, or those of ``page_list`` ("33, 365-369", counted from 1). With ``recheck``
        the corrected pages are looked at once more and a wrong correction is taken back.
        ``whole`` reviews every page of the book, 60 at a time, going on from where an
        earlier whole review stopped unless ``restart`` (ADR-103)."""
        from pubify import externals
        from pubify.review import model

        d = self._dir(book_id)
        chosen = None
        if whole:
            pass
        elif page_list is not None and str(page_list).strip():
            try:
                chosen = model.parse_pages(str(page_list))
            except model.ModelReviewError as exc:
                raise AppError(str(exc)) from None
            if len(chosen) > REVIEW_PAGES[1]:
                raise AppError(f"at most {REVIEW_PAGES[1]} pages in one review")
        elif not isinstance(pages, int) or isinstance(pages, bool) or not REVIEW_PAGES[0] <= pages <= REVIEW_PAGES[1]:
            raise AppError(f"pages must be {REVIEW_PAGES[0]} to {REVIEW_PAGES[1]}")
        if externals.claude() is None:
            raise AppError("Claude Code is not installed on this computer")
        with self.lock:
            if self.jobs.get(book_id, {}).get("state") in ("queued", "running"):
                return self.jobs[book_id]
            if self._result(d)["state"] != "done":
                raise AppError("convert the book first")
            self.jobs[book_id] = {"state": "queued", "kind": "review", "options": {
                "pages": pages, "page_list": chosen, "recheck": recheck is not False, "whole": bool(whole), "restart": bool(restart)}}
            job = self.jobs[book_id]
            self.review_errors.pop(book_id, None)
        self.queue.put(book_id)
        return job

    def cancel(self, book_id: str) -> dict:
        """Stop what is queued or running for a book (ADR-092). A job that waits is taken
        off the queue. A model review that runs is stopped: its models are ended and
        the book stays as it was, unless the corrections are already in it, in which
        case only their second look is left out. A conversion that runs is not stopped."""
        self._dir(book_id)
        with self.lock:
            job = self.jobs.get(book_id)
            if not job or job.get("state") not in ("queued", "running"):
                raise AppError("nothing is waiting or running for this book")
            if job["state"] == "queued":
                self.jobs.pop(book_id)  # the worker passes over an id with no job
                return {"cancelled": "queued"}
            if job.get("kind") != "review":
                raise AppError("a conversion that runs cannot be stopped")
            job["cancelling"] = True
            self.cancels[book_id].set()
            return {"cancelled": "running"}

    def remove(self, book_id: str) -> dict:
        """Take a book out of the library (ADR-126): its folder with the PDF, the EPUB, the
        corrections and the reviews. Not while something waits or runs for it. The
        folder leaves the library in one step (a rename), then is deleted; what a file
        in use keeps back is deleted when the app next starts."""
        d = self._dir(book_id)
        with self.lock:
            if (self.jobs.get(book_id) or {}).get("state") in ("queued", "running"):
                raise AppError("the book is being worked on; cancel that first")
            server = self.review_servers.pop(book_id, None)
            self.reviews.pop(book_id, None)
            self.jobs.pop(book_id, None)
            self.review_errors.pop(book_id, None)
            for key in [k for k in self.sources if k[0] == book_id]:
                self.sources.pop(key)
            gone = self.root / f"{REMOVED}{book_id}-{secrets.token_hex(4)}"
            try:
                d.rename(gone)
            except OSError as exc:
                raise AppError(f"the book's folder is in use: {exc}") from None
        if server is not None:
            threading.Thread(target=lambda: (server.shutdown(), server.server_close()), daemon=True).start()
        shutil.rmtree(gone, ignore_errors=True)
        return {"removed": book_id, "left": gone.name if gone.exists() else None}

    def _worker(self) -> None:
        while True:
            book_id = self.queue.get()
            try:
                self._run(book_id)
            finally:
                self.queue.task_done()

    def _run(self, book_id: str) -> None:
        from pubify import progress
        from pubify.convert import convert
        from pubify.preflight import inspect_pdf

        with self.lock:
            job = self.jobs.get(book_id)
            if job is None or job.get("state") != "queued":
                return  # cancelled while it waited
            review = job.get("kind") == "review"
            if not review:
                job.update(state="running", started=time.time())
        if review:
            # one review at a time: until its turn comes the job waits, and is shown and
            # cancelled as one that waits (it has not begun, there is nothing to stop)
            with self.reviewing:
                with self.lock:
                    if self.jobs.get(book_id) is not job or job.get("state") != "queued":
                        return  # cancelled while it waited for the review before it
                    job.update(state="running", started=time.time())
                    self.cancels[book_id] = threading.Event()
                return self._run_model_review(book_id, job)
        log = progress.Log(self.root / book_id / LOG_NAME, echo=self.echo, label=self._meta(self.root / book_id)["name"])

        def heard(stage: str, done: int | None, total: int | None) -> None:
            job.update(stage=stage, done=done, total=total)
            log(stage, done, total)

        try:
            pdf = self.pdf(book_id)
            job["page_count"] = inspect_pdf(pdf, max_pages=1)["document"]["page_count"]
            log.line(f"convert {pdf.name}: {job['page_count']} pages, options {json.dumps(job['options'], ensure_ascii=False)}")
            opts = job["options"]
            out = self.root / book_id / "out"
            # the corrections made in the review page stay with the book (ADR-076); one whose
            # block is no longer the same is set aside by the conversion (ADR-075)
            corrections = out.with_name(out.name + ".overrides.json")
            asked = dict(cache_dir=self.cache, tables=opts["tables"], overrides=corrections if corrections.is_file() else None,
                         profile=None if opts["profile"] == "default" else opts["profile"], force=opts["force"], ocr=opts.get("ocr"), **self.convert_opts)
            if self.workers > 1:
                code = _convert_apart(pdf, out, asked, heard, self.workers)
            else:
                with progress.listen(heard):
                    code = convert(pdf, out, **asked)
            log.finish(f"exit code {code}")
            with self.lock:
                self.jobs.pop(book_id, None)
        except Exception as exc:  # noqa: BLE001 - shown on the page; the app keeps serving
            log.failed(exc)
            with self.lock:
                # a conversion that ran apart names its own error first; its traceback is in the log
                told = str(exc).splitlines()[0] if isinstance(exc, ConversionFailed) and str(exc) else f"{type(exc).__name__}: {exc}"
                self.jobs[book_id] = {"state": "failed", "message": told}

    def _run_model_review(self, book_id: str, job: dict) -> None:
        """Bundle, reviewer, apply. The corrections join the book's own corrections file
        and the book is rebuilt in place, so the review page and 'convert again' see
        them. Whatever stops the review, the book stays as it was."""
        import shutil

        from pubify.review import busy, model

        d = self.root / book_id
        out, work = d / "out", d / "review"
        corrections = out.with_name(out.name + ".overrides.json")
        try:
            pdf = self.pdf(book_id)
            shutil.rmtree(work, ignore_errors=True)
            opts = job["options"]

            def progress(phase: str, pages: int, at: dict | None = None) -> None:
                job.update(phase=phase, page_count=pages, **({"whole": at} if at else {}))

            # held from before the corrections are read until they are written or put back:
            # the review page saves none meanwhile, so none is lost
            if opts.get("whole"):
                # part by part; a part that stops puts the corrections back itself, and the
                # parts before it stay in the book (ADR-103)
                with busy.hold(out, "model review"):
                    model.review_whole(out, pdf, work, recheck=opts.get("recheck", True), cache=self.cache, progress=progress,
                                       cancel=self.cancels[book_id], restart=opts.get("restart", False))
                return
            with busy.hold(out, "model review"):
                before = corrections.read_bytes() if corrections.is_file() else None
                try:
                    model.review_book(out, pdf, work, pages=opts.get("page_list"), auto=opts["pages"], recheck=opts.get("recheck", True),
                                      base=corrections if before is not None else None, cache=self.cache, progress=progress,
                                      cancel=self.cancels[book_id])
                except BaseException:
                    if before is None:
                        corrections.unlink(missing_ok=True)
                    else:
                        corrections.write_bytes(before)
                    raise
        except Exception as exc:  # noqa: BLE001 - shown on the page; the app keeps serving
            with self.lock:
                self.review_errors[book_id] = "cancelled" if isinstance(exc, model.ReviewCancelled) else f"{type(exc).__name__}: {exc}"
        finally:
            with self.lock:
                self.jobs.pop(book_id, None)
                self.cancels.pop(book_id, None)

    def wait(self) -> None:
        """Until the queue is empty (tests)."""
        self.queue.join()

    # ------------------------------------------------------------------ review

    def review(self, book_id: str) -> str:
        """Start (once) a review server for the book; its URL."""
        from pubify.review.server import ReviewApp, ReviewError, make_server

        with self.lock:
            if book_id in self.reviews:
                return self.reviews[book_id]
        d = self._dir(book_id)
        try:
            review = ReviewApp(d / "out", self.pdf(book_id), cache_dir=self.cache, title=self._meta(d)["name"])
        except ReviewError as exc:
            raise AppError(str(exc)) from None
        server = make_server(review)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        with self.lock:
            self.reviews[book_id] = url
            self.review_servers[book_id] = server
        return url

    def state(self) -> dict:
        from pubify import externals

        return {"library": str(self.root), "now": time.time(), "books": self.books(), "default_tables": self.tables,
                "ocr": {"available": ocr_engine.available(), "languages": list(ocr_engine.LANGUAGES)},
                "tools": [{"tool": t["tool"], "found": t["found"], "without": t["without"]} for t in externals.report()]}


class ConversionFailed(RuntimeError):
    """A conversion that failed in its own process; the message ends with its traceback."""


_children: set = set()


def _stop_children() -> None:
    for child in list(_children):
        if child.is_alive():
            child.terminate()


def _convert_child(events, pdf: str, out: str, asked: dict, page_jobs: int) -> None:
    """Runs in a process of its own: the conversion, its progress and its result as events."""
    import os
    import traceback

    from pubify import progress
    from pubify.convert import PAGE_JOBS_ENV, convert

    os.environ[PAGE_JOBS_ENV] = str(page_jobs)
    try:
        with progress.listen(lambda stage, done, total: events.put(("progress", stage, done, total))):
            code = convert(Path(pdf), Path(out), **asked)
        events.put(("done", code))
    except BaseException as exc:  # noqa: BLE001 - told to the app, which shows it
        events.put(("failed", f"{type(exc).__name__}: {exc}", traceback.format_exc()))


def _convert_apart(pdf: Path, out: Path, asked: dict, heard, sharing: int) -> int:
    """Convert in a child process and pass on what it reports (ADR-108). Two books at a
    time need two processes: PDFium must not be used by two threads of one process, and
    the parts of a conversion written in Python would wait for each other."""
    import atexit
    import multiprocessing

    from pubify.convert import page_jobs

    ctx = multiprocessing.get_context("spawn")
    events = ctx.Queue()
    # not a daemon: the conversion starts worker processes of its own to read the pages
    child = ctx.Process(target=_convert_child, args=(events, str(pdf), str(out), asked, max(1, page_jobs() // sharing)))
    if not _children:
        atexit.register(_stop_children)
    _children.add(child)
    child.start()
    try:
        while True:
            try:
                event = events.get(timeout=0.5)
            except queue.Empty:
                if child.is_alive():
                    continue
                try:
                    event = events.get(timeout=1.0)  # what it said last, if anything
                except queue.Empty:
                    raise ConversionFailed(f"the conversion process ended without a result (exit code {child.exitcode})") from None
            if event[0] == "progress":
                heard(*event[1:])
            elif event[0] == "done":
                return event[1]
            else:
                raise ConversionFailed(f"{event[1]}\n{event[2]}")
    finally:
        child.join(timeout=30)
        _children.discard(child)


def _handler(lib: Library, token: str, port_ref: list[int]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "pubify-app"

        def log_message(self, *_):  # quiet
            pass

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in {f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}"}

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._json(403, {"error": "forbidden host"})
            path = self.path.split("?", 1)[0]
            try:
                if path == "/":
                    page = PAGE_HTML.replace("__TOKEN__", token).replace("__LIBRARY__", html.escape(str(lib.root)))
                    return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
                if path == "/api/state":
                    return self._json(200, lib.state())
                m = _LOG.match(path)
                if m:
                    return self._send(200, lib.log(m.group(1)).encode("utf-8"), "text/plain; charset=utf-8")
                m = _READ.match(path)
                if m:
                    _, name = lib.epub(m.group(1))
                    page = VIEWER_HTML.replace("__ID__", m.group(1)).replace("__NAME__", html.escape(Path(name).stem))
                    return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
                m = _READING.match(path)
                if m:
                    return self._json(200, reading.manifest(lib.epub(m.group(1))[0]))
                m = _MEMBER.match(path)
                if m:
                    body, ctype = reading.member(lib.epub(m.group(1))[0], unquote(m.group(2)))
                    # the book is shown, never run: no script, no request to anywhere else
                    return self._send(200, body, ctype, {"Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'none'; img-src 'self' data:"})
                m = _SOURCE.match(path)
                if m:
                    return self._send(200, lib.source_page(m.group(1), int(m.group(2))), "image/jpeg", {"Cache-Control": "private, max-age=600"})
                m = _EPUB.match(path)
                if m:
                    epub, name = lib.epub(m.group(1))
                    ascii_name = name.encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
                    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"
                    return self._send(200, epub.read_bytes(), "application/epub+zip", {"Content-Disposition": disposition})
            except (AppError, reading.ReadingError) as exc:
                return self._json(404, {"error": str(exc)})
            return self._json(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if not self._host_ok():
                return self._json(403, {"error": "forbidden host"})
            if not secrets.compare_digest(self.headers.get("X-App-Token", ""), token):
                return self._json(403, {"error": "missing or wrong token"})
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length") or 0)
            try:
                if path == "/api/upload":
                    book_id = lib.add(unquote(self.headers.get("X-File-Name") or "book.pdf"), self.rfile, length)
                    return self._json(200, {"id": book_id})
                if length > MAX_BODY:
                    return self._json(413, {"error": "request too large"})
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    return self._json(400, {"error": "body is not JSON"})
                if not isinstance(payload, dict):
                    raise AppError("expected a JSON object")
                m = _CONVERT.match(path)
                if m:
                    return self._json(202, lib.enqueue(m.group(1), profile=payload.get("profile", "default"),
                                                       tables=payload.get("tables"), force=payload.get("force") is True,
                                                       ocr=payload.get("ocr") or None))
                m = _REVIEW.match(path)
                if m:
                    return self._json(200, {"url": lib.review(m.group(1))})
                m = _CANCEL.match(path)
                if m:
                    return self._json(200, lib.cancel(m.group(1)))
                m = _REMOVE.match(path)
                if m:
                    return self._json(200, lib.remove(m.group(1)))
                m = _MODEL_REVIEW.match(path)
                if m:
                    return self._json(202, lib.enqueue_model_review(m.group(1), pages=payload.get("pages", 12), page_list=payload.get("page_list"),
                                                                    recheck=payload.get("recheck") is not False,
                                                                    whole=payload.get("whole") is True, restart=payload.get("restart") is True))
            except AppError as exc:
                return self._json(400, {"error": str(exc)})
            return self._json(404, {"error": "not found"})

        def do_PUT(self):  # noqa: N802
            return self._json(405, {"error": "method not allowed"})

        do_DELETE = do_PATCH = do_PUT

    return Handler


def make_server(lib: Library, port: int = 0, token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    """Bind to 127.0.0.1 only; port 0 picks a free one. Returns the server and its token."""
    token = token or secrets.token_urlsafe(24)
    port_ref = [port]
    server = ThreadingHTTPServer(("127.0.0.1", port), _handler(lib, token, port_ref))
    port_ref[0] = server.server_address[1]
    return server, token


def serve(lib: Library, port: int = 0, open_browser: bool = True) -> None:
    server, _ = make_server(lib, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"pubify app: {url}  (library {lib.root}; {lib.workers} conversion(s) at a time; Ctrl+C to stop)", flush=True)
    lib.echo = lambda line: print(line, flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        _stop_children()
