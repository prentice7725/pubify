"""Review server: 127.0.0.1 only, standard library only.

Routes (nothing else is served; no file path ever comes from a request):

* ``GET /``                      the review page
* ``GET /api/book``              pages, blocks of the converted book, overrides, rebuild status
* ``GET /api/page/<n>.png``      source page ``n`` rendered
* ``GET /api/status``            rebuild status
* ``POST /api/overrides``        add a correction (token)
* ``POST /api/overrides/<id>/delete``  remove one (token)
* ``POST /api/rebuild``          convert the book again with the corrections (token)

Requests whose Host is not localhost/127.0.0.1 are refused (a page on another site
cannot reach the server through DNS rebinding), and every write needs the per-session
token embedded in the page. The source PDF is only read.
"""
from __future__ import annotations

import html
import io
import json
import re
import secrets
import threading
import webbrowser
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pypdfium2 as pdfium

from techbook import schemas
from techbook.convert import block_target
from techbook.preflight import sha256_file
from techbook.review import busy
from techbook.review.page import PAGE_HTML

MAX_BODY = 1 << 20
_PAGE_PNG = re.compile(r"^/api/page/(\d{1,5})\.png$")
_DELETE = re.compile(r"^/api/overrides/([A-Za-z0-9_.-]{1,64})/delete$")
EDIT_ACTIONS = {"replace_code", "replace_text", "set_kind", "drop", "merge_next", "split", "reparse_page", "set_region"}


REBUILD = "rebuild from the review page"


class ReviewError(Exception):
    pass


class ReviewApp:
    """State of one review session: the book folder, its source PDF and the overrides file
    beside the folder (``<book folder>.overrides.json``, which a rebuild does not replace).
    A rebuild asks for what the book was built with (its pages, table mode, tier, title,
    authors and profile, ADR-074); ``tables`` and ``convert_opts`` replace those."""

    def __init__(self, book_dir: Path, pdf: Path, cache_dir: Path | None = None, tables: str | None = None,
                 author: str = "reviewer", convert_opts: dict | None = None, title: str | None = None):
        self.book_dir, self.pdf = Path(book_dir), Path(pdf)
        self.title = title or self.book_dir.name
        content = self.book_dir / "content.json"
        if not content.exists():
            raise ReviewError(f"{self.book_dir} has no content.json; convert the book first")
        self.sha = json.loads(content.read_text(encoding="utf-8"))["ir"]["document"]["source_sha256"]
        if sha256_file(self.pdf) != self.sha:
            raise ReviewError(f"{self.pdf.name} is not the source of {self.book_dir.name} (hash differs)")
        self.cache_dir, self.tables, self.author = cache_dir, tables, author
        self.convert_opts = convert_opts or {}
        self.overrides_path = self.book_dir.with_name(self.book_dir.name + ".overrides.json")
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.status = {"state": "idle", "exit_code": None, "message": ""}
        self._renders: OrderedDict[int, bytes] = OrderedDict()

    # ------------------------------------------------------------------ reads

    def book(self) -> dict:
        ir = json.loads((self.book_dir / "content.json").read_text(encoding="utf-8"))["ir"]
        blocks = []
        for b in ir["blocks"]:
            c = b["content"]
            text = c.get("text") if "text" in c else c.get("logical_text") if "logical_text" in c else c.get("alt", "")
            if b["kind"] == "table":
                text = " | ".join(cell["text"] for cell in c.get("cells", [])[:40])
            # the editor saves the text it was given, so an editable block is sent whole;
            # what cannot be edited is only a preview
            editable = "text" in c or "logical_text" in c
            blocks.append({"id": b["id"], "kind": b["kind"], "spans": [{"page": s["page_index"], "bbox": s["bbox"]} for s in b["source_spans"]],
                           "text": (text or "") if editable else (text or "")[:4000], "editable": editable,
                           "review": b["qa"]["status"] == "REVIEW_REQUIRED"})
        pages = [{"index": p["page_index"], "width": p["canonical_width"], "height": p["canonical_height"]} for p in ir["pages"]]
        return {"title": self.title, "pages": pages, "blocks": blocks, "overrides": self._overrides()["overrides"],
                "status": self.status, "flags": self._flags(), "held": self._held(), "unresolved": self._unresolved()}

    def _unresolved(self) -> list[dict]:
        """What the model review saw and could not correct (``model-review.json``, ADR-079):
        page, block and the problem in its words, for a person to look at."""
        try:
            found = json.loads((self.book_dir / "model-review.json").read_text(encoding="utf-8")).get("unresolved")
        except (OSError, ValueError, AttributeError):
            return []
        out = []
        for u in found if isinstance(found, list) else []:
            if isinstance(u, dict) and isinstance(u.get("page_index"), int) and not isinstance(u["page_index"], bool):
                out.append({"page": u["page_index"], "block_id": u["block_id"] if isinstance(u.get("block_id"), str) else None,
                            "problem": str(u.get("problem") or "")[:1000]})
        return out

    def _held(self) -> list[dict]:
        """Corrections the last build set aside: their block changed or is gone (ADR-075)."""
        qa = self.book_dir / "qa-report.json"
        return json.loads(qa.read_text(encoding="utf-8")).get("overrides_held", []) if qa.exists() else []

    def _flags(self) -> list[dict]:
        """Preservation findings of the last build (ADR-029), for the flagged-pages list."""
        qa = self.book_dir / "qa-report.json"
        if not qa.exists():
            return []
        found = json.loads(qa.read_text(encoding="utf-8")).get("preservation", {}).get("findings", [])
        return [{"page": f["page_index"], "rule": f["rule"], "message": f["message"], "bbox": f.get("bbox")} for f in found]

    def page_png(self, index: int) -> bytes:
        with self.lock:
            if index in self._renders:
                self._renders.move_to_end(index)
                return self._renders[index]
        pdf = pdfium.PdfDocument(str(self.pdf))
        try:
            if not 0 <= index < len(pdf):
                raise ReviewError(f"no page {index}")
            img = pdf[index].render(scale=1.5).to_pil().convert("RGB")
        finally:
            pdf.close()
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        data = buf.getvalue()
        with self.lock:
            self._renders[index] = data
            while len(self._renders) > 8:
                self._renders.popitem(last=False)
        return data

    # ------------------------------------------------------------------ writes

    def _overrides(self) -> dict:
        if self.overrides_path.exists():
            return json.loads(self.overrides_path.read_text(encoding="utf-8"))
        return {"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": self.sha, "overrides": []}

    def _save(self, doc: dict) -> None:
        problems = schemas.errors("overrides", doc)
        if problems:
            raise ReviewError("; ".join(problems[:3]))
        tmp = self.overrides_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.overrides_path)

    def add_override(self, payload: dict) -> dict:
        action = payload.get("action")
        if action not in EDIT_ACTIONS:
            raise ReviewError(f"unknown action {action!r}")
        allowed = {"action", "block_id", "text", "logical_text", "kind", "at", "page_index", "engine", "bbox", "region_kind", "reason"}
        entry = {k: v for k, v in payload.items() if k in allowed}
        entry["reason"] = (str(entry.get("reason") or "") or "corrected in the review page")[:500]
        entry["author"] = self.author
        if action == "set_region":
            pages = {p["index"]: p for p in self.book()["pages"]}
            box = entry.get("bbox")
            page = pages.get(entry.get("page_index"))
            if page is None:
                raise ReviewError(f"no page {entry.get('page_index')} in this book")
            if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)
                    and 0 <= box[0] < box[2] <= page["width"] + 1 and 0 <= box[1] < box[3] <= page["height"] + 1):
                raise ReviewError(f"the region {box} is not a rectangle on page {entry.get('page_index')}")
            entry["bbox"] = [round(float(v), 2) for v in box]
        if entry.get("block_id"):
            # what the block is now, so a later build applies this only to the same block (ADR-075)
            ir = json.loads((self.book_dir / "content.json").read_text(encoding="utf-8"))["ir"]
            block = next((b for b in ir["blocks"] if b["id"] == entry["block_id"]), None)
            if block is not None:
                entry["target"] = block_target(block)
        with self.lock:
            self._free()
            doc = self._overrides()
            # a page re-run with another engine replaces all its blocks: corrections to
            # those blocks and the re-run cannot both apply
            def page_of(o):
                m = re.match(r"p(\d+)-", o.get("block_id") or "")
                return int(m.group(1)) if m else None
            rerun = {o["page_index"] for o in doc["overrides"] if o["action"] == "reparse_page"}
            if action == "reparse_page":
                if entry.get("page_index") in {page_of(o) for o in doc["overrides"] if o["action"] != "reparse_page"}:
                    raise ReviewError(f"page {entry.get('page_index')} has corrections; undo them before re-running the page")
                if entry.get("page_index") in rerun:
                    raise ReviewError(f"page {entry.get('page_index')} is already re-run")
            elif page_of(entry) in rerun and not str(entry.get("block_id", "")).startswith(f"p{page_of(entry)}-r"):
                raise ReviewError(f"page {page_of(entry)} is re-run with another engine; rebuild, then correct its new blocks")
            used = {ov["id"] for ov in doc["overrides"]}
            n = len(doc["overrides"]) + 1
            while f"ov-{n:04d}" in used:
                n += 1
            entry = {"id": f"ov-{n:04d}", **entry}
            doc["overrides"].append(entry)
            self._save(doc)
        return entry

    def _free(self) -> None:
        """A model review reads the corrections, rebuilds for minutes and writes them back
        (or puts back what it found): one saved here meanwhile would be lost."""
        by = busy.holder(self.book_dir)
        if by is not None and by != REBUILD:
            raise ReviewError(f"this book is in use ({by}); corrections can be changed when that is done")

    def remove_override(self, override_id: str) -> None:
        with self.lock:
            self._free()
            doc = self._overrides()
            kept = [ov for ov in doc["overrides"] if ov["id"] != override_id]
            if len(kept) == len(doc["overrides"]):
                raise ReviewError(f"no override {override_id}")
            doc["overrides"] = kept
            self._save(doc)

    def rebuild(self, wait: bool = False) -> dict:
        """Convert the book again with the overrides; the stage cache keeps unchanged pages."""
        with self.lock:
            if self.status["state"] == "running":
                return self.status
            self.status = {"state": "running", "exit_code": None, "message": ""}

        def work():
            from techbook.convert import OverrideError, convert, rebuild_options

            try:
                with busy.hold(self.book_dir, REBUILD):  # a model review does not start on a book that is being rebuilt
                    opts = {**rebuild_options(self.book_dir), **({"tables": self.tables} if self.tables else {}), **self.convert_opts}
                    code = convert(self.pdf, self.book_dir, overrides=self.overrides_path if self.overrides_path.exists() else None,
                                   cache_dir=self.cache_dir, **opts)
                self.status = {"state": "done", "exit_code": code, "message": ""}
            except busy.Busy as exc:
                self.status = {"state": "failed", "exit_code": None, "message": str(exc)}
            except OverrideError as exc:
                self.status = {"state": "failed", "exit_code": None, "message": str(exc)}
            except Exception as exc:  # noqa: BLE001 - report to the page, keep serving
                self.status = {"state": "failed", "exit_code": None, "message": f"{type(exc).__name__}: {exc}"}

        t = threading.Thread(target=work, daemon=True)
        t.start()
        if wait:
            t.join()
        return self.status


def _handler(app: ReviewApp, port_ref: list[int]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "techbook-review"

        def log_message(self, *_):  # quiet
            pass

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in {f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}"}

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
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
                    page = PAGE_HTML.replace("__TOKEN__", app.token).replace("__TITLE__", html.escape(app.title))
                    return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
                if path == "/api/book":
                    return self._json(200, app.book())
                if path == "/api/status":
                    return self._json(200, app.status)
                m = _PAGE_PNG.match(path)
                if m:
                    return self._send(200, app.page_png(int(m.group(1))), "image/png")
            except ReviewError as exc:
                return self._json(404, {"error": str(exc)})
            return self._json(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if not self._host_ok():
                return self._json(403, {"error": "forbidden host"})
            if not secrets.compare_digest(self.headers.get("X-Review-Token", ""), app.token):
                return self._json(403, {"error": "missing or wrong token"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._json(413, {"error": "request too large"})
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                return self._json(400, {"error": "body is not JSON"})
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/overrides":
                    if not isinstance(payload, dict):
                        raise ReviewError("expected a JSON object")
                    return self._json(200, app.add_override(payload))
                m = _DELETE.match(path)
                if m:
                    app.remove_override(m.group(1))
                    return self._json(200, {"removed": m.group(1)})
                if path == "/api/rebuild":
                    return self._json(202, app.rebuild())
            except ReviewError as exc:
                return self._json(400, {"error": str(exc)})
            return self._json(404, {"error": "not found"})

        def do_PUT(self):  # noqa: N802
            return self._json(405, {"error": "method not allowed"})

        do_DELETE = do_PATCH = do_PUT

    return Handler


def make_server(app: ReviewApp, port: int = 0) -> ThreadingHTTPServer:
    """Bind to 127.0.0.1 only; port 0 picks a free one."""
    port_ref = [port]
    server = ThreadingHTTPServer(("127.0.0.1", port), _handler(app, port_ref))
    port_ref[0] = server.server_address[1]
    return server


def serve(app: ReviewApp, port: int = 0, open_browser: bool = True) -> None:
    server = make_server(app, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"review: {url}  (Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
