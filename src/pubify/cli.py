"""Command-line interface: ``pubify <command>`` (``pubify --help`` lists them)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pubify import __version__, exitcodes


def _pages(spec: str) -> list[int]:
    """Page numbers as a PDF viewer counts them, from 1 ("1-4,8"), to zero-based indices."""
    pages: list[int] = []
    for part in spec.split(","):
        a, dash, b = part.strip().partition("-")
        try:
            first, last = int(a), int(b if dash else a)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a page range: {part!r} (use e.g. 1-4,8)") from None
        if first < 1 or last < first:
            raise argparse.ArgumentTypeError(f"not a page range: {part!r} (pages count from 1)")
        pages += range(first - 1, last)
    return pages


def _parse_pages(spec: str | list[int] | None) -> list[int] | None:
    return _pages(spec) if isinstance(spec, str) else spec or None


def _lenient(code: int, strict: bool) -> int:
    """A book that converted with no failed check exits 0; exit 2 (review or a device
    test still to do) only with --strict (ADR-058)."""
    return code if strict or code != exitcodes.REVIEW else exitcodes.OK


def _logged(ns: argparse.Namespace, run):
    """Run a conversion with what it is doing on the screen (unless --quiet) and in
    --log FILE (ADR-102). A run that fails leaves its traceback in the file."""
    from pubify import progress

    if ns.quiet and not ns.log:
        return run()
    log = progress.Log(Path(ns.log) if ns.log else None, echo=None if ns.quiet else lambda s: print(s, file=sys.stderr, flush=True))
    try:
        with progress.listen(log):
            code = run()
    except Exception as exc:
        log.echo = None  # the screen gets the error from whoever catches it
        log.failed(exc)
        raise
    log.finish(f"exit code {code}")
    return code


def _cmd_convert(ns: argparse.Namespace) -> int:
    from pubify.conventions import ConventionsError
    from pubify.convert import OverrideError, convert
    from pubify.publish.profile import ProfileError
    from pubify.tiers import TierError

    src = Path(ns.pdf)
    if not src.is_file():
        print(f"error: input not found: {src}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    copy_to = None
    if ns.out:
        out = Path(ns.out)
    else:  # book.pdf -> ./book.epub, with the reports in ./book.techbook/
        out, copy_to = Path(f"{src.stem}.techbook"), Path(f"{src.stem}.epub")
        if copy_to.exists() and not (out / "run-status.json").is_file():
            print(f"error: {copy_to} exists and was not made by pubify here; pass --out to choose a folder", file=sys.stderr)
            return exitcodes.INPUT_FAILURE
    if src.resolve().is_relative_to(out.resolve()):
        print("error: --out must not contain the input PDF", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    try:
        code = _logged(ns, lambda: convert(src, out, _parse_pages(ns.pages), overrides=Path(ns.overrides) if ns.overrides else None,
                       title=ns.title, epubcheck=not ns.no_epubcheck, cache_dir=Path(ns.cache_dir) if ns.cache_dir else None,
                       tables=ns.tables, golden_dirs=[Path(g) for g in ns.golden_dir] or None,
                       authors=ns.author or None, profile=ns.profile, tier=ns.tier, force=ns.force,
                       tiers_file=Path(ns.tiers) if ns.tiers else None, ocr=ns.ocr))
    except OverrideError as exc:
        print(f"error: overrides rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    except ProfileError as exc:
        print(f"error: profile rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    except ConventionsError as exc:
        print(f"error: conventions rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    except TierError as exc:
        print(f"error: tiers rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    if (out / "kept-pdf.json").exists():
        kept = json.loads((out / "kept-pdf.json").read_text(encoding="utf-8"))
        print(f"{src.name}: {kept['message']}", file=sys.stderr)
        return _lenient(code, ns.strict)
    status = json.loads((out / "run-status.json").read_text(encoding="utf-8"))
    print(f"{src.name}: execution={status['execution']['status']} conformance={status['conformance']['status']} "
          f"fidelity={status['fidelity']['status']} reader={status['reader']['status']} label={status['artifact_label']} exit={code}", file=sys.stderr)
    if code == exitcodes.INPUT_FAILURE:
        return code
    from pubify.convert import epub_path

    epub = epub_path(out)
    if copy_to is not None and epub.is_file():
        import shutil

        shutil.copyfile(epub, copy_to)
        epub = copy_to
    for line in _summary(src, out, epub, status):
        print(line, file=sys.stderr)
    return _lenient(code, ns.strict)


def _summary(src: Path, out: Path, epub: Path, status: dict) -> list[str]:
    """What a person needs after a conversion: where the book is, whether a check
    failed, and which pages to look at."""
    conf = status["conformance"]["status"]
    verdict = {"PASS": "EPUBCheck passed", "FAIL": "EPUBCheck FAILED", "NOT_RUN": "EPUBCheck not run (pubify doctor)"}.get(conf, f"EPUBCheck {conf}")
    lines = [f"wrote {epub} ({verdict})"]
    try:
        qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return lines
    pages = [i + 1 for i in (qa.get("preservation") or {}).get("pages") or []]
    if pages:
        shown = ", ".join(map(str, pages[:8])) + (f" and {len(pages) - 8} more" if len(pages) > 8 else "")
        lines.append(f"pages to look at: {shown}")
    return lines


def _cmd_convert_batch(ns: argparse.Namespace) -> int:
    from pubify.convert import BatchInputError, convert_batch, find_pdfs

    out = Path(ns.out_dir)
    try:
        pdfs = find_pdfs(ns.pdfs, recursive=ns.recursive)
    except BatchInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    if any(p.resolve().is_relative_to(out.resolve()) for p in pdfs if p.exists()):
        print("error: --out-dir must not contain input PDFs", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    from pubify.publish.profile import ProfileError, load

    try:
        load(ns.profile)  # refuse a bad profile before any book starts
    except ProfileError as exc:
        print(f"error: profile rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    _break_is_interrupt()
    from pubify.tiers import TierError, declared

    try:
        for p in pdfs:  # refuse a bad tiers file before any book starts
            declared(p, Path(ns.tiers) if ns.tiers else None)
    except TierError as exc:
        print(f"error: tiers rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    code = convert_batch(pdfs, out, resume=ns.resume, jobs=ns.jobs, progress=lambda line: print(line, file=sys.stderr, flush=True),
                         tables=ns.tables, epubcheck=not ns.no_epubcheck, profile=ns.profile,
                         force=ns.force, tiers_file=Path(ns.tiers) if ns.tiers else None, ocr=ns.ocr,
                         cache_dir=Path(ns.cache_dir) if ns.cache_dir else None, golden_dirs=[Path(g) for g in ns.golden_dir] or None)
    status = json.loads((out / "batch-status.json").read_text(encoding="utf-8"))
    counts = ", ".join(f"{k} {v}" for k, v in status["counts"].items() if v)
    print(f"batch {status['state']}: {counts}; status in {out / 'batch-status.json'}", file=sys.stderr)
    if status["state"] == "cancelled":
        print("run again with --resume to convert the cancelled books", file=sys.stderr)
    return _lenient(code, ns.strict)


TIERS_FILE_HELP = "techbook-tiers.json"


def _tier_args(parser: argparse.ArgumentParser, single: bool) -> None:
    if single:
        parser.add_argument("--tier", type=int, choices=[1, 2, 3], help="book tier: 1 IT, 2 general, 3 keep as PDF (overrides the tiers file)")
    parser.add_argument("--tiers", help=f"tiers file, PDF file name -> tier (default: {TIERS_FILE_HELP} beside each PDF)")
    parser.add_argument("--force", action="store_true", help="convert a tier 3 book (keep as PDF) anyway")


def _break_is_interrupt() -> None:
    """Windows: Ctrl+Break ends a process without a KeyboardInterrupt by default; make it
    cancel a batch the way Ctrl+C does (FR-021)."""
    import signal

    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)


def _cmd_doctor(ns: argparse.Namespace) -> int:
    import platform

    from pubify import externals

    cfg = externals.config_path()
    print(f"pubify {__version__}, Python {platform.python_version()}")
    print(f"settings: {cfg}" + ("" if cfg.is_file() else " (none; optional)"))
    for t in externals.report():
        if t["found"]:
            print(f"  ok       {t['tool']}: {t['path']}")
            continue
        print(f"  missing  {t['tool']}: {t.get('problem') or 'not found'}")
        print(f"           without it {t['without']}")
        print(f"           install: {t['install']}")
    print("None of these is required: pubify converts with its Python packages alone.")
    return exitcodes.OK


def _cmd_app(ns: argparse.Namespace) -> int:
    from pubify.app.server import Library, default_library, serve

    serve(Library(Path(ns.library) if ns.library else default_library(), workers=ns.jobs), port=ns.port, open_browser=not ns.no_browser)
    return exitcodes.OK


def _cmd_model_review(ns: argparse.Namespace) -> int:
    from pubify.convert import OverrideError
    from pubify.preflight import sha256_file
    from pubify.publish.profile import ProfileError
    from pubify.review import busy, model

    book, pdf = Path(ns.book), Path(ns.pdf)
    content = book / "content.json"
    if not content.is_file() or not (book / "qa-report.json").is_file() or not pdf.is_file():
        print(f"error: need a converted book folder and its PDF ({book}, {pdf})", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    if sha256_file(pdf) != json.loads(content.read_text(encoding="utf-8"))["ir"]["document"]["source_sha256"]:
        print(f"error: {pdf.name} is not the source of {book.name} (hash differs)", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    if ns.step == "run" and ns.all and ns.pages:
        print("error: --all reviews every page; leave out --pages", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    try:
        if ns.step == "run":
            # in place, as the app does it: the corrections join the book's own file, and
            # whatever stops the review leaves the book and that file as they were
            saved = book.with_name(book.name + ".overrides.json")
            with busy.hold(book, "model review"):  # no correction is saved from the review page meanwhile
                before = saved.read_bytes() if saved.is_file() else None
                try:
                    if ns.all:  # every page, 60 at a time; a part that stops keeps the parts before it (ADR-103)
                        r = model.review_whole(book, pdf, book.with_name(book.name + ".review"), recheck=not ns.no_recheck,
                                               cache=Path(ns.cache_dir) if ns.cache_dir else None, restart=ns.restart,
                                               progress=lambda phase, n, at: print(
                                                   f"part {at['part']}/{at['parts']} ({at['done']}/{at['total']} pages done) {phase}: {n} pages",
                                                   file=sys.stderr, flush=True))
                    else:
                        r = model.review_book(book, pdf, book.with_name(book.name + ".review"), pages=ns.pages, auto=ns.auto,
                                              recheck=not ns.no_recheck, base=saved if before is not None else None,
                                              cache=Path(ns.cache_dir) if ns.cache_dir else None,
                                              progress=lambda phase, n: print(f"{phase}: {n} pages", file=sys.stderr, flush=True))
                except BaseException:
                    if ns.all:  # each part put back what was its own
                        raise
                    if before is None:
                        saved.unlink(missing_ok=True)
                    else:
                        saved.write_bytes(before)
                    raise
            res = {"pages_counted_from_1": [p + 1 for p in r["pages"]], "accepted": len(r["accepted"]), "rejected": len(r["rejected"]),
                   "withdrawn": len(r["withdrawn"]), "unresolved": len(r["unresolved"]), "build": r["build"],
                   "report": str(book / "model-review.json"), **({"recheck_error": r["recheck_error"]} if r.get("recheck_error") else {})}
            if r.get("whole"):
                res["whole"] = {"pages_done": len(r["pages"]), **{k: v for k, v in r["whole"].items() if k != "source_sha256"}}
                res["pages_counted_from_1"] = f"{len(r['pages'])} pages"
        elif ns.step == "bundle":
            res = model.bundle(book, pdf, Path(ns.out), ns.pages, ns.auto, not ns.no_hints)
            res["pages_counted_from_1"] = [p + 1 for p in res["pages"]]
        else:
            r = model.apply(book, pdf, Path(ns.corrections), Path(ns.out), Path(ns.base) if ns.base else None,
                            Path(ns.cache_dir) if ns.cache_dir else None)
            res = {"accepted": len(r["accepted"]), "rejected": len(r["rejected"]), "unresolved": len(r["unresolved"]),
                   "build": r["build"], "report": str(Path(ns.out) / "model-review.json")}
    except (model.ModelReviewError, busy.Busy, OverrideError, ProfileError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return exitcodes.OK


STRICT_HELP = "exit 2 while the book still needs a review or a device test (default: exit 0 when no check failed)"
PAGES_HELP = "only these pages, counted from 1 as a PDF viewer does, e.g. 1-4,8"
PROFILE_HELP = "look of the book: default, compact, or a JSON file (schemas/style-profile.schema.json)"
OCR_HELP = ("read pages without a text layer (scans) with the local OCR engine, in this language; "
            "needs the ocr extra (RapidOCR), which fetches its models on first use")
TABLES_HELP = "hybrid (default): Docling reads pages that look like tables, when it is installed; native: never"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pubify",
        description="Turn the PDF of a technical book into a reflowable EPUB 3, and report what the conversion lost.",
        epilog="Start with: pubify app (a page in your browser), or pubify convert book.pdf (writes book.epub here). "
               "pubify doctor shows which optional tools were found.")
    p.add_argument("--version", action="version", version=f"pubify {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    pa = sub.add_parser("app", help="open the converter in the browser: drop PDFs, take EPUBs (this PC only)",
                        description="A local page (127.0.0.1 only) to drop PDFs on, follow the conversions and download the EPUBs. "
                                    "Books are kept in the library folder (default ~/TechBook).")
    pa.add_argument("--library", help="folder for the PDFs and their conversions (default: TechBook in your home folder)")
    pa.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: a free one)")
    pa.add_argument("--no-browser", action="store_true", help="do not open the browser")
    pa.add_argument("--jobs", type=int, default=2, help="books converted at the same time, each in a process of its own (default 2; 1 converts in the app's own process)")
    pa.set_defaults(func=_cmd_app)

    pc = sub.add_parser("convert", help="convert one PDF to EPUB", description="Convert one PDF to EPUB 3. "
                        "Without --out, book.pdf becomes book.epub in the current folder and the reports go to book.techbook/.")
    pc.add_argument("pdf")
    pc.add_argument("--out", help="folder for the EPUB and its reports (replaced as a whole)")
    pc.add_argument("--pages", type=_pages, help=PAGES_HELP)
    pc.add_argument("--title", help="book title (default: from the PDF)")
    pc.add_argument("--author", action="append", default=[], help="author, repeatable (default: from the PDF or its first pages)")
    pc.add_argument("--profile", help=PROFILE_HELP)
    pc.add_argument("--overrides", help="corrections to apply (JSON, schemas/overrides.schema.json), as the review page of pubify app saves them")
    pc.add_argument("--tables", choices=["hybrid", "native"], default="hybrid", help=TABLES_HELP)
    pc.add_argument("--ocr", choices=["ko", "ja", "en"], help=OCR_HELP)
    pc.add_argument("--no-epubcheck", action="store_true", help="skip the EPUBCheck conformance check")
    pc.add_argument("--cache-dir", help="keep intermediate results here, so a second run is faster")
    pc.add_argument("--golden-dir", action="append", default=[], help="reference annotations to score against (development)")
    pc.add_argument("--strict", action="store_true", help=STRICT_HELP)
    pc.add_argument("--quiet", action="store_true", help="do not print what the conversion is doing")
    pc.add_argument("--log", metavar="FILE", help="also write what the conversion is doing, and the traceback of a failure, to this file")
    _tier_args(pc, single=True)
    pc.set_defaults(func=_cmd_convert)

    pb = sub.add_parser("convert-batch", help="convert many PDFs; one failure does not stop the rest",
                        description="Convert PDFs and folders of PDFs into one output folder each. Ctrl+C cancels; --resume skips finished books.")
    pb.add_argument("pdfs", nargs="+", help="PDF files and folders (a folder stands for the PDFs directly inside it, in name order)")
    pb.add_argument("--out-dir", required=True, help="one folder per book is made in here")
    pb.add_argument("--recursive", action="store_true", help="folders also stand for the PDFs in their subfolders")
    pb.add_argument("--resume", action="store_true", help="skip books already converted from the same input and settings")
    pb.add_argument("--jobs", type=int, default=1, help="books converted at once (Docling needs memory per job)")
    pb.add_argument("--ocr", choices=["ko", "ja", "en"], help=OCR_HELP + "; the same language for every book")
    pb.add_argument("--profile", help=PROFILE_HELP)
    pb.add_argument("--tables", choices=["hybrid", "native"], default="hybrid", help=TABLES_HELP)
    pb.add_argument("--no-epubcheck", action="store_true", help="skip the EPUBCheck conformance check")
    pb.add_argument("--cache-dir", help="keep intermediate results here, so a second run is faster")
    pb.add_argument("--golden-dir", action="append", default=[], help="reference annotations to score against (development)")
    pb.add_argument("--strict", action="store_true", help=STRICT_HELP)
    _tier_args(pb, single=False)
    pb.set_defaults(func=_cmd_convert_batch)

    pm = sub.add_parser("model-review", help="a reviewer model compares pages with the source and corrects the book's structure (needs Claude Code)",
                        description="Model review of a converted book (ADR-065): 'bundle' writes source pages next to the phone "
                                    "rendering with a block list (manifest.json) for a reviewer model; 'apply' checks the "
                                    "corrections it wrote and rebuilds the book with them; 'run' does all of it with the reviewer "
                                    "run through Claude Code on this computer, then looks at the corrected pages once more "
                                    "(ADR-089). The converter app (pubify app) starts the same review with a button.")
    msub = pm.add_subparsers(dest="step", required=True, metavar="STEP")
    mr = msub.add_parser("run", help="review a converted book in place: bundle, reviewer model, apply, second look")
    mr.add_argument("book", help="folder of a conversion (its corrections go to <folder>.overrides.json)")
    mr.add_argument("pdf", help="the PDF it was converted from (checked by hash)")
    mr.add_argument("--pages", type=_pages, help="these pages, counted from 1, at most 60 (default: the pages most worth a look)")
    mr.add_argument("--auto", type=int, default=12, help="how many pages to pick without --pages (default 12)")
    mr.add_argument("--all", action="store_true", help="every page of the book, 60 at a time; goes on from where an earlier --all stopped")
    mr.add_argument("--restart", action="store_true", help="with --all: review every page again, not only those left")
    mr.add_argument("--no-recheck", action="store_true", help="do not look at the corrected pages again")
    mr.add_argument("--cache-dir", help="the cache the book was converted with, so the rebuild reuses it")
    mb = msub.add_parser("bundle", help="write the review bundle (images and manifest.json) for some pages")
    mb.add_argument("book", help="folder of a conversion")
    mb.add_argument("pdf", help="the PDF it was converted from (checked by hash)")
    mb.add_argument("out", help="folder for the bundle (holds book content: keep it private)")
    mb.add_argument("--pages", type=_pages, help="these pages, counted from 1 (default: the pages most worth a look)")
    mb.add_argument("--auto", type=int, default=12, help="how many pages to pick without --pages (default 12)")
    mb.add_argument("--no-hints", action="store_true", help="leave out the engine's per-block hints")
    ma = msub.add_parser("apply", help="apply a reviewer's corrections.json and rebuild the book")
    ma.add_argument("book", help="folder of the conversion the bundle was made from")
    ma.add_argument("pdf", help="the PDF it was converted from (checked by hash)")
    ma.add_argument("corrections", help="the reviewer's corrections.json")
    ma.add_argument("--out", required=True, help="folder for the corrected book")
    ma.add_argument("--base", help="overrides already applied to the book, kept under the new ones")
    ma.add_argument("--cache-dir", help="the cache the book was converted with, so the rebuild reuses it")
    pm.set_defaults(func=_cmd_model_review)

    pd = sub.add_parser("doctor", help="show which optional tools (EPUBCheck, Docling, Claude Code) were found")
    pd.set_defaults(func=_cmd_doctor)

    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ns = build_parser().parse_args(argv)
    return ns.func(ns)
