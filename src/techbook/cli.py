"""Command-line interface. M0a implements ``inspect`` only (ARCHITECTURE F)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from techbook import __version__, exitcodes
from techbook.preflight import DEFAULT_MAX_PAGES, DEFAULT_TIMEOUT_SECONDS, inspect_pdf


def _write_atomic(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def _cmd_inspect(ns: argparse.Namespace) -> int:
    src = Path(ns.pdf)
    if not src.is_file():
        print(f"error: input not found: {src}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    if ns.output and Path(ns.output).resolve() == src.resolve():
        print("error: --output would overwrite the input PDF", file=sys.stderr)
        return exitcodes.INPUT_FAILURE

    report = inspect_pdf(src, max_pages=ns.max_pages, timeout_seconds=ns.timeout)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if ns.output:
        _write_atomic(Path(ns.output), text)
        ex = report["execution"]
        print(
            f"{report['input']['file_name']}: {report['classification']['kind']} "
            f"status={ex['status']} pages={ex['pages_examined']}/{report['document']['page_count']} exit={ex['exit_code']}",
            file=sys.stderr,
        )
    else:
        sys.stdout.write(text)
    return report["execution"]["exit_code"]


def _parse_pages(spec: str | None) -> list[int] | None:
    if not spec:
        return None
    pages: list[int] = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        pages += list(range(int(a), int(b or a) + 1))
    return pages


def _cmd_extract(ns: argparse.Namespace) -> int:
    from techbook import schemas
    from techbook.engines.native import extract

    src = Path(ns.pdf)
    if not src.is_file():
        print(f"error: input not found: {src}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    if Path(ns.output).resolve() == src.resolve():
        print("error: --output would overwrite the input PDF", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    try:
        result = extract(src, _parse_pages(ns.pages))
    except Exception as exc:  # noqa: BLE001 - reported as an input/conversion failure
        print(f"error: extraction failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    problems = schemas.errors("book-ir", result["ir"])
    _write_atomic(Path(ns.output), json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    if problems:
        print("error: IR failed schema validation: " + "; ".join(problems[:5]), file=sys.stderr)
        return exitcodes.VERIFY_FAILURE
    blocks = result["ir"]["blocks"]
    review = any(b["qa"]["status"] in ("REVIEW_REQUIRED", "FAIL") for b in blocks) or result["issues"]
    print(f"{src.name}: {len(blocks)} blocks, {len(result['issues'])} issues", file=sys.stderr)
    return exitcodes.REVIEW if review else exitcodes.OK


def _cmd_convert(ns: argparse.Namespace) -> int:
    from techbook.convert import OverrideError, convert
    from techbook.publish.profile import ProfileError
    from techbook.tiers import TierError

    src = Path(ns.pdf)
    if not src.is_file():
        print(f"error: input not found: {src}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    out = Path(ns.out)
    if src.resolve().is_relative_to(out.resolve()):
        print("error: --out must not contain the input PDF", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    try:
        code = convert(src, out, _parse_pages(ns.pages), writer=ns.writer, overrides=Path(ns.overrides) if ns.overrides else None,
                       title=ns.title, epubcheck=not ns.no_epubcheck, cache_dir=Path(ns.cache_dir) if ns.cache_dir else None,
                       tables=ns.tables, golden_dirs=[Path(g) for g in ns.golden_dir] or None,
                       authors=ns.author or None, profile=ns.profile, tier=ns.tier, force=ns.force,
                       tiers_file=Path(ns.tiers) if ns.tiers else None)
    except OverrideError as exc:
        print(f"error: overrides rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    except ProfileError as exc:
        print(f"error: profile rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    except TierError as exc:
        print(f"error: tiers rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    if (out / "kept-pdf.json").exists():
        kept = json.loads((out / "kept-pdf.json").read_text(encoding="utf-8"))
        print(f"{src.name}: {kept['message']}", file=sys.stderr)
        return code
    status = json.loads((out / "run-status.json").read_text(encoding="utf-8"))
    print(f"{src.name}: execution={status['execution']['status']} conformance={status['conformance']['status']} "
          f"fidelity={status['fidelity']['status']} reader={status['reader']['status']} label={status['artifact_label']} exit={code}", file=sys.stderr)
    return code


def _cmd_convert_batch(ns: argparse.Namespace) -> int:
    from techbook.convert import BatchInputError, convert_batch, find_pdfs

    out = Path(ns.out_dir)
    try:
        pdfs = find_pdfs(ns.pdfs, recursive=ns.recursive)
    except BatchInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    if any(p.resolve().is_relative_to(out.resolve()) for p in pdfs if p.exists()):
        print("error: --out-dir must not contain input PDFs", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    from techbook.publish.profile import ProfileError, load

    try:
        load(ns.profile)  # refuse a bad profile before any book starts
    except ProfileError as exc:
        print(f"error: profile rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    _break_is_interrupt()
    from techbook.tiers import TierError, declared

    try:
        for p in pdfs:  # refuse a bad tiers file before any book starts
            declared(p, Path(ns.tiers) if ns.tiers else None)
    except TierError as exc:
        print(f"error: tiers rejected: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    code = convert_batch(pdfs, out, resume=ns.resume, jobs=ns.jobs, progress=lambda line: print(line, file=sys.stderr, flush=True),
                         writer=ns.writer, tables=ns.tables, epubcheck=not ns.no_epubcheck, profile=ns.profile,
                         force=ns.force, tiers_file=Path(ns.tiers) if ns.tiers else None,
                         cache_dir=Path(ns.cache_dir) if ns.cache_dir else None, golden_dirs=[Path(g) for g in ns.golden_dir] or None)
    status = json.loads((out / "batch-status.json").read_text(encoding="utf-8"))
    counts = ", ".join(f"{k} {v}" for k, v in status["counts"].items() if v)
    print(f"batch {status['state']}: {counts}; status in {out / 'batch-status.json'}", file=sys.stderr)
    if status["state"] == "cancelled":
        print("run again with --resume to convert the cancelled books", file=sys.stderr)
    return code


TIERS_FILE_HELP = "techbook-tiers.json"


def _tier_args(parser: argparse.ArgumentParser, single: bool) -> None:
    if single:
        parser.add_argument("--tier", type=int, choices=[1, 2, 3], help="book tier: 1 IT, 2 general, 3 keep as PDF (overrides the tiers file)")
    parser.add_argument("--tiers", help=f"tiers file, PDF file name -> tier (default: {TIERS_FILE_HELP} beside each PDF)")
    parser.add_argument("--force", action="store_true", help="convert a tier 3 book (keep as PDF) anyway")


def _cmd_check(ns: argparse.Namespace) -> int:
    from techbook.preflight import sha256_file
    from techbook.qa import preservation

    out, pdf = Path(ns.out), Path(ns.pdf)
    content = out / "content.json"
    if not content.is_file() or not pdf.is_file():
        print(f"error: need a converted book folder and its PDF ({out}, {pdf})", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    ir = json.loads(content.read_text(encoding="utf-8"))["ir"]
    if sha256_file(pdf) != ir["document"]["source_sha256"]:
        print(f"error: {pdf.name} is not the source of {out.name} (hash differs)", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    rec = preservation.check(ir, pdf)
    if ns.json:
        print(json.dumps(rec, ensure_ascii=False, indent=1))
        return exitcodes.OK
    for f in rec["findings"]:
        print(f"page {f['page_index']}: {f['rule']}: {f['message']}")
    print(f"{out.name}: {rec['findings_total']} finding(s) on {len(rec['pages'])} page(s): "
          + ", ".join(f"{k.split('.')[1]} {v}" for k, v in rec["counts"].items()), file=sys.stderr)
    return exitcodes.OK


def _cmd_tier(ns: argparse.Namespace) -> int:
    from techbook.cache import StageCache
    from techbook.convert import BatchInputError, _native_ir, find_pdfs
    from techbook.preflight import inspect_pdf, sha256_file
    from techbook.tiers import TierError, decide

    try:
        pdfs = find_pdfs(ns.pdfs, recursive=ns.recursive)
    except BatchInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    cache = StageCache(Path(ns.cache_dir) if ns.cache_dir else None)
    worst = exitcodes.OK
    for pdf in pdfs:
        pre = inspect_pdf(pdf)
        if pre["execution"]["exit_code"] == exitcodes.INPUT_FAILURE:
            print(f"{pdf.name}: unreadable", file=sys.stderr)
            worst = exitcodes.INPUT_FAILURE
            continue
        ir = _native_ir(pdf, sha256_file(pdf), list(range(pre["document"]["page_count"])), cache)["ir"]
        try:
            rec = decide(ir, pdf, None, Path(ns.tiers) if ns.tiers else None)
        except TierError as exc:
            print(f"error: tiers rejected: {exc}", file=sys.stderr)
            return exitcodes.INPUT_FAILURE
        f = rec["features"]
        print(f"{pdf.name}: tier {rec['applied']} ({rec['name']}) by {rec['decided_by']}; suggested {rec['suggested']}: {rec['reason']} "
              f"[figure area {f['figure_area_share']:.2f}, picture pages {f['figure_heavy_pages']:.2f}, "
              f"figures/page {f['figures_per_page']:.2f}, code lines/page {f['code_lines_per_page']:.1f}]")
    return worst


def _break_is_interrupt() -> None:
    """Windows: Ctrl+Break ends a process without a KeyboardInterrupt by default; make it
    cancel a batch the way Ctrl+C does (FR-021)."""
    import signal

    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)


def _cmd_record_reader(ns: argparse.Namespace) -> int:
    from techbook.reader import RecordError, record

    try:
        code = record(Path(ns.out), Path(ns.result))
    except RecordError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    status = json.loads((Path(ns.out) / "run-status.json").read_text(encoding="utf-8"))
    print(f"reader={status['reader']['status']} verified={status['verified']} label={status['artifact_label']} exit={code}", file=sys.stderr)
    return code


def _cmd_restyle(ns: argparse.Namespace) -> int:
    from techbook.convert import RestyleError, restyle
    from techbook.publish.profile import ProfileError

    out = Path(ns.out)
    try:
        code = restyle(out, Path(ns.pdf), profile=ns.profile, epubcheck=not ns.no_epubcheck, title=ns.title,
                       authors=ns.author or None, golden_dirs=[Path(g) for g in ns.golden_dir] or None)
    except (RestyleError, ProfileError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    status = json.loads((out / "run-status.json").read_text(encoding="utf-8"))
    print(f"{out.name}: restyled with {ns.profile or 'default'} conformance={status['conformance']['status']} exit={code}", file=sys.stderr)
    return code


def _cmd_review(ns: argparse.Namespace) -> int:
    from techbook.review.server import ReviewApp, ReviewError, serve

    golden = [Path(g) for g in ns.golden_dir] or None
    try:
        app = ReviewApp(Path(ns.out), Path(ns.pdf), cache_dir=Path(ns.cache_dir) if ns.cache_dir else None, tables=ns.tables,
                        author=ns.reviewer, convert_opts={"golden_dirs": golden} if golden else None)
    except ReviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exitcodes.INPUT_FAILURE
    serve(app, port=ns.port, open_browser=not ns.no_browser)
    return exitcodes.OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="techbook", description="TechBook Reflow (M2: inspect, extract, convert, convert-batch, restyle, record-reader, review)")
    p.add_argument("--version", action="version", version=f"techbook {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    pi = sub.add_parser("inspect", help="Preflight a PDF and emit a triage JSON report")
    pi.add_argument("pdf", help="input PDF (opened read-only)")
    pi.add_argument("--output", "-o", help="write JSON here (atomic); default: stdout")
    pi.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES, help=f"page limit (default {DEFAULT_MAX_PAGES})")
    pi.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help=f"seconds (default {DEFAULT_TIMEOUT_SECONDS:g})")
    pi.set_defaults(func=_cmd_inspect)

    pe = sub.add_parser("extract", help="Native baseline engine: write Book IR JSON (M0b)")
    pe.add_argument("pdf")
    pe.add_argument("--output", "-o", required=True)
    pe.add_argument("--pages", help="zero-based page indices, e.g. 0-3,7")
    pe.set_defaults(func=_cmd_extract)

    pc = sub.add_parser("convert", help="PDF -> EPUB 3 with QA report, status axes and review page (M0c)")
    pc.add_argument("pdf")
    pc.add_argument("--out", required=True, help="output directory (replaced atomically)")
    pc.add_argument("--pages", help="zero-based page indices, e.g. 0-3,7")
    pc.add_argument("--writer", choices=["direct", "pandoc"], default="direct")
    pc.add_argument("--overrides", help="reviewer corrections JSON (schemas/overrides.schema.json)")
    pc.add_argument("--title")
    pc.add_argument("--author", action="append", default=[], help="dc:creator (repeatable); default: PDF Info author when trustworthy")
    pc.add_argument("--no-epubcheck", action="store_true")
    pc.add_argument("--cache-dir", help="stage cache directory (resume across runs)")
    pc.add_argument("--tables", choices=["hybrid", "native"], default="hybrid", help="hybrid: Docling on table-candidate pages (O-11)")
    pc.add_argument("--golden-dir", action="append", default=[], help="golden directory; fills the fidelity axis for covered pages")
    pc.add_argument("--profile", help="style profile: default, compact, or a JSON file (schemas/style-profile.schema.json)")
    _tier_args(pc, single=True)
    pc.set_defaults(func=_cmd_convert)

    pb = sub.add_parser("convert-batch", help="Convert several PDFs or folders of PDFs; failures are isolated, Ctrl+C cancels, --resume skips finished books")
    pb.add_argument("pdfs", nargs="+", help="PDF files and folders (a folder stands for the PDFs directly inside it, in name order)")
    pb.add_argument("--out-dir", required=True)
    pb.add_argument("--recursive", action="store_true", help="folders also stand for the PDFs in their subfolders")
    pb.add_argument("--resume", action="store_true", help="skip books already converted from the same input and settings")
    pb.add_argument("--writer", choices=["direct", "pandoc"], default="direct")
    pb.add_argument("--tables", choices=["hybrid", "native"], default="hybrid")
    pb.add_argument("--cache-dir")
    pb.add_argument("--golden-dir", action="append", default=[])
    pb.add_argument("--no-epubcheck", action="store_true")
    pb.add_argument("--jobs", type=int, default=1, help="books converted at once in worker processes (Docling needs memory per job)")
    pb.add_argument("--profile", help="style profile: default, compact, or a JSON file")
    _tier_args(pb, single=False)
    pb.set_defaults(func=_cmd_convert_batch)

    pt = sub.add_parser("tier", help="Show each book's tier: 1 IT, 2 general, 3 keep as PDF (suggestion, tiers file, numbers; ADR-027)")
    pt.add_argument("pdfs", nargs="+", help="PDF files and folders")
    pt.add_argument("--recursive", action="store_true")
    pt.add_argument("--tiers", help=f"tiers file (default: {TIERS_FILE_HELP} beside each PDF)")
    pt.add_argument("--cache-dir", help="stage cache directory (the native extraction is reused)")
    pt.set_defaults(func=_cmd_tier)

    pk = sub.add_parser("check", help="Preservation checks on a converted book: PDF text and graphics the book does not show, running headers, link targets (ADR-029)")
    pk.add_argument("out", help="output directory of a conversion")
    pk.add_argument("--pdf", required=True, help="the source PDF of that conversion (checked by hash)")
    pk.add_argument("--json", action="store_true", help="print the full record as JSON")
    pk.set_defaults(func=_cmd_check)

    ps = sub.add_parser("restyle", help="Build a converted book's EPUB again with another style profile, without extracting again (FR-022)")
    ps.add_argument("out", help="output directory of a conversion")
    ps.add_argument("--pdf", required=True, help="the source PDF of that conversion (checked by hash, opened read-only)")
    ps.add_argument("--profile", help="style profile: default, compact, or a JSON file")
    ps.add_argument("--title")
    ps.add_argument("--author", action="append", default=[])
    ps.add_argument("--golden-dir", action="append", default=[])
    ps.add_argument("--no-epubcheck", action="store_true")
    ps.set_defaults(func=_cmd_restyle)

    pr = sub.add_parser("record-reader", help="Record a device reading test in run-status.json (reader axis)")
    pr.add_argument("out", help="output directory of a conversion")
    pr.add_argument("--result", required=True, help="reader test JSON (schemas/reader-test.schema.json)")
    pr.set_defaults(func=_cmd_record_reader)

    pv = sub.add_parser("review", help="Review a converted book in the browser: source page and blocks side by side, corrections, rebuild (M2)")
    pv.add_argument("out", help="output directory of a conversion")
    pv.add_argument("--pdf", required=True, help="the source PDF of that conversion (checked by hash, opened read-only)")
    pv.add_argument("--cache-dir", help="stage cache of the conversion, so a rebuild reuses unchanged pages")
    pv.add_argument("--tables", choices=["hybrid", "native"], default="hybrid")
    pv.add_argument("--golden-dir", action="append", default=[])
    pv.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (0 picks a free one)")
    pv.add_argument("--reviewer", default="reviewer", help="name recorded as the author of corrections")
    pv.add_argument("--no-browser", action="store_true")
    pv.set_defaults(func=_cmd_review)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ns = build_parser().parse_args(argv)
    return ns.func(ns)
