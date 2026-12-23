"""Run engines on the benchmark selection and evaluate them (M0b).

Each run unit is one split ("dev" or "holdout") of one book: its pages are copied
into a subset PDF (private, under the output dir) and every engine converts that
subset in an isolated, offline child process (``pubify.isolation``).

    uv run python -m bench.run --engines native,docling,daikeren,pdf2epub --split all --out output/bench/<id>
    uv run python -m bench.run --engines native --split dev --smoke      # contract AC-03

Raw engine outputs stay under ``--out`` (git-ignored). With ``--matrix DIR`` the
numeric results (no book text) are written to ``DIR/matrix.csv`` and
``DIR/runs.json``. ``--smoke`` writes only to a temporary directory and checks
that the native engine produces schema-valid IR for every unit.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import tempfile
from pathlib import Path

import pypdfium2 as pdfium

from bench.evaluate import evaluate
from bench.views import view_from_epub, view_from_ir
from pubify import externals
from pubify import schemas
from pubify.engines.docling_adapter import to_ir as docling_to_ir
from pubify.isolation import build_env, run
from pubify.convert import epub_path

ROOT = Path(__file__).resolve().parents[1]
ENGINES_DIR = externals.engines_dir() or ROOT / "engines"  # comparison engines; see pubify.externals
DOCLING_MODELS = Path(os.environ.get("DOCLING_ARTIFACTS_PATH", Path.home() / ".cache" / "docling" / "models"))
PANDOC_DIR = ENGINES_DIR / "pandoc" / "pandoc-3.14"
TIMEOUT = {"native_hybrid": 3600, "native_direct": 600, "native": 300, "docling": 1800, "daikeren": 1800, "daikeren_wincwd": 1800, "pdf2epub": 900}
ENGINE_VERSIONS = {
    "native_hybrid": "pubify convert --tables hybrid (native IR + Docling tables on candidate pages, EPUBCheck 5.4.0)",
    "native_direct": "pubify convert --tables native (native IR, own EPUB writer, EPUBCheck 5.4.0)",
    # the Pandoc writer is gone: saved runs can still be evaluated again (--reuse), new ones cannot be made
    "native_pandoc": "pubify convert --writer pandoc (native IR, pandoc 3.14, EPUBCheck 5.4.0)",
    "native": "pubify 0.0.1",
    "docling": "docling 2.115.0 (docling-core 2.108.0, torch 2.15.0 cpu)",
    "daikeren": "pdf-to-epub 0.1.0 @03f0251 (docling 2.115.0, pandoc 3.14)",
    "daikeren_wincwd": "pdf-to-epub 0.1.0 @03f0251, run with cwd at the drive root (Windows path workaround, engine code unchanged)",
    "pdf2epub": "pdf2epub-v2 0.1.0 @139c32f (PyMuPDF 2.1, EbookLib 0.21)",
}
# The "native" engine in its child process: the native IR of a PDF written as JSON
# ({"ir", "issues"}), exit 2 when a block needs review, 4 when the IR fails its schema,
# 3 when the PDF cannot be read.
NATIVE_EXTRACT = """\
import json, os, sys
from pathlib import Path
from pubify import exitcodes, schemas
from pubify.engines.native import extract

src, out = sys.argv[1], sys.argv[2]
try:
    result = extract(Path(src), None)
except Exception as exc:
    print(f"error: extraction failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    raise SystemExit(exitcodes.INPUT_FAILURE)
problems = schemas.errors("book-ir", result["ir"])
with open(out + ".tmp", "w", encoding="utf-8") as fh:
    fh.write(json.dumps(result, ensure_ascii=False, indent=1) + "\\n")
os.replace(out + ".tmp", out)
if problems:
    print("error: IR failed schema validation: " + "; ".join(problems[:5]), file=sys.stderr)
    raise SystemExit(exitcodes.VERIFY_FAILURE)
blocks = result["ir"]["blocks"]
review = any(b["qa"]["status"] in ("REVIEW_REQUIRED", "FAIL") for b in blocks) or result["issues"]
print(f"{len(blocks)} blocks, {len(result['issues'])} issues", file=sys.stderr)
raise SystemExit(exitcodes.REVIEW if review else exitcodes.OK)
"""


def units(selection: dict, split: str) -> list[dict]:
    out = []
    for book in selection["books"]:
        for sp in ("dev", "holdout"):
            if split not in ("all", sp):
                continue
            pages = sorted({p for r in book["ranges"] if r["split"] == sp for p in range(r["first_page_index"], r["last_page_index"] + 1)})
            if pages:
                out.append({"book": book, "split": sp, "pages": pages, "id": f"{book['book_id']}__{sp}"})
    return out


def make_subset(src: Path, pages: list[int], dst: Path) -> None:
    if dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    pdf = pdfium.PdfDocument(str(src))
    new = pdfium.PdfDocument.new()
    new.import_pages(pdf, pages)
    tmp = dst.with_suffix(".tmp")
    new.save(str(tmp))
    new.close()
    pdf.close()
    os.replace(tmp, dst)


def source_text(pdf_path: Path) -> str:
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        parts = []
        for i in range(len(pdf)):
            tp = pdf[i].get_textpage()
            parts.append(tp.get_text_range())
            tp.close()
        return "\n".join(parts)
    finally:
        pdf.close()


def run_engine(engine: str, subset: Path, unit: dict, work: Path) -> tuple[dict, dict | None]:
    """Return (run record, view or None)."""
    work.mkdir(parents=True, exist_ok=True)
    lang = unit["book"]["languages"][0]
    if engine in ("native_direct", "native_hybrid"):
        env = build_env([Path(sys.executable).parent, Path("C:/Windows/System32"), Path(os.environ.get("JAVA_HOME", "C:/Program Files/Java")) / "bin"] + _java_dirs(),
                        {"TECHBOOK_EPUBCHECK_JAR": os.environ.get("TECHBOOK_EPUBCHECK_JAR", str(ENGINES_DIR / "epubcheck-5.4.0" / "epubcheck.jar"))})
        out = work / "conv"
        tables = "hybrid" if engine == "native_hybrid" else "native"
        res = run([sys.executable, "-m", "pubify", "convert", str(subset), "--out", str(out), "--tables", tables], work, env, TIMEOUT[engine])
        epub = epub_path(out)
        rec = res.to_dict()
        if (out / "qa-report.json").exists():
            qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
            rt = qa["roundtrip"]
            rec |= {"epubcheck_status": qa["epubcheck"]["status"], "epubcheck_errors": qa["epubcheck"].get("errors"), "epubcheck_warnings": qa["epubcheck"].get("warnings"),
                    "roundtrip_status": rt.get("status"), "ids_kept": rt.get("ids_kept"), "ids_expected": rt.get("ids_expected"),
                    "pagebreaks_kept": rt.get("pagebreaks_in_epub"), "pagebreaks_expected": rt.get("pagebreaks_expected"),
                    "review_required_blocks": len(qa["review_required"]), "epub_bytes": epub.stat().st_size if epub.exists() else None}
        return rec, (view_from_epub(epub) if epub.exists() else None)
    if engine == "native":
        env = build_env([Path(sys.executable).parent])
        out = work / "ir.json"
        res = run([sys.executable, "-X", "utf8", "-c", NATIVE_EXTRACT, str(subset), str(out)], work, env, TIMEOUT[engine])
        view = None
        if out.exists():
            data = json.loads(out.read_text(encoding="utf-8"))
            problems = schemas.errors("book-ir", data["ir"])
            view = view_from_ir(data["ir"])
            res_d = res.to_dict() | {"schema_errors": problems[:3]}
            return res_d, view
        return res.to_dict(), None
    if engine == "docling":
        env = build_env([ENGINES_DIR / "venv-docling" / "Scripts"], {"DOCLING_ARTIFACTS_PATH": str(DOCLING_MODELS), "OMP_NUM_THREADS": "8"})
        outdir = work / "out"
        cmd = [str(ENGINES_DIR / "venv-docling" / "Scripts" / "docling.exe"), "convert", str(subset), "--to", "json", "--image-export-mode", "placeholder",
               "--tables", "--table-mode", "accurate", "--device", "cpu", "--no-ocr", "--artifacts-path", str(DOCLING_MODELS), "--output", str(outdir)]
        res = run(cmd, work, env, TIMEOUT[engine])
        js = list(outdir.glob("*.json")) if outdir.exists() else []
        if res.returncode == 0 and js:
            doc = json.loads(js[0].read_text(encoding="utf-8"))
            ir = docling_to_ir(doc, unit["book"]["sha256"], unit["pages"], len(unit["pages"]), ENGINE_VERSIONS["docling"])
            problems = schemas.errors("book-ir", ir)
            (work / "ir.json").write_text(json.dumps(ir, ensure_ascii=False), encoding="utf-8")
            return res.to_dict() | {"schema_errors": problems[:3]}, view_from_ir(ir)
        return res.to_dict(), None
    if engine in ("daikeren", "daikeren_wincwd"):
        env = build_env([ENGINES_DIR / "venv-docling" / "Scripts", PANDOC_DIR], {"DOCLING_ARTIFACTS_PATH": str(DOCLING_MODELS), "OMP_NUM_THREADS": "8"})
        epub = work / "out.epub"
        cmd = [str(ENGINES_DIR / "venv-docling" / "Scripts" / "pdf-to-epub.exe"), str(subset), "-o", str(epub), "--device", "cpu",
               "--language", lang, "--overwrite", "--work-dir", str(work / "wd")]
        # As published, pdf-to-epub resolves Docling's drive-less image paths against the
        # working directory, which fails on Windows. The workaround variant starts it at
        # the drive root so those paths resolve; nothing in the engine is modified.
        cwd = Path(work.anchor) if engine == "daikeren_wincwd" else work
        res = run(cmd, cwd, env, TIMEOUT[engine], log_dir=work)
    elif engine == "pdf2epub":
        env = build_env([ENGINES_DIR / "venv-pdf2epub" / "Scripts"])
        epub = work / "out.epub"
        cmd = [str(ENGINES_DIR / "venv-pdf2epub" / "Scripts" / "pdf2epub.exe"), str(subset), "-o", str(epub), "--ocr", "off", "--device", "cpu",
               "--temp-dir", str(work / "tmp")]
        res = run(cmd, work, env, TIMEOUT[engine])
    else:
        raise ValueError(engine)
    if epub.exists():
        return res.to_dict(), view_from_epub(epub)
    return res.to_dict(), None


def _java_dirs() -> list[Path]:
    import shutil as _sh
    j = _sh.which("java")
    return [Path(j).parent] if j else []


def rebuild_view(engine: str, work: Path, unit: dict | None = None) -> dict | None:
    """Rebuild the comparison view from an engine's saved raw output (``--reuse``),
    so evaluator, adapter or view changes never require running the engines again."""
    ir_path, epub = work / "ir.json", work / "out.epub"
    raw = list((work / "out").glob("*.json")) if (work / "out").exists() else []
    if engine == "docling" and raw and unit is not None:
        doc = json.loads(raw[0].read_text(encoding="utf-8"))
        ir = docling_to_ir(doc, unit["book"]["sha256"], unit["pages"], len(unit["pages"]), ENGINE_VERSIONS["docling"])
        ir_path.write_text(json.dumps(ir, ensure_ascii=False), encoding="utf-8")
        return view_from_ir(ir)
    if engine in ("native", "docling") and ir_path.exists():
        data = json.loads(ir_path.read_text(encoding="utf-8"))
        return view_from_ir(data["ir"] if "ir" in data else data)
    if engine in ("native_direct", "native_pandoc", "native_hybrid") and (epub_path(work / "conv")).exists():
        return view_from_epub(epub_path(work / "conv"))
    if engine in ("daikeren", "daikeren_wincwd", "pdf2epub") and epub.exists():
        return view_from_epub(epub)
    return None


GOLDEN_DIR = ROOT / "tests" / "golden_private"


def load_golden(book_id: str, golden_dir: Path | None = None) -> dict | None:
    p = (golden_dir or GOLDEN_DIR) / f"{book_id}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", default="native")
    ap.add_argument("--selection", type=Path, default=ROOT / "bench" / "selection.json")
    ap.add_argument("--split", choices=["dev", "holdout", "all"], default="dev")
    ap.add_argument("--books", help="comma-separated book ids (default: all)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--matrix", type=Path, help="directory for matrix.csv / runs.json (numbers only)")
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--golden-dir", type=Path, help="golden directory (default tests/golden_private)")
    ap.add_argument("--reuse", action="store_true", help="re-evaluate saved engine outputs instead of running engines again")
    ns = ap.parse_args(argv)

    out = (ns.out or Path(tempfile.mkdtemp(prefix="pubify-bench-"))).resolve()
    if ns.smoke and ns.out is None:
        print(f"smoke output: {out}")
    selection = json.loads(ns.selection.read_text(encoding="utf-8"))
    engines = [e.strip() for e in ns.engines.split(",") if e.strip()]
    wanted = set(ns.books.split(",")) if ns.books else None
    rows, records, failures = [], [], []

    for unit in units(selection, ns.split):
        if wanted and unit["book"]["book_id"] not in wanted:
            continue
        src = ROOT / "target" / unit["book"]["file_name"]
        subset = out / "subsets" / f"{unit['id']}.pdf"
        make_subset(src, unit["pages"], subset)
        src_text = source_text(subset)
        golden = load_golden(unit["book"]["book_id"], ns.golden_dir)
        g_units = [golden["units"][str(p)] for p in unit["pages"] if str(p) in golden["units"]] if golden else None
        for engine in engines:
            work = out / engine / unit["id"]
            if ns.reuse and (work / "rec.json").exists():
                rec = json.loads((work / "rec.json").read_text(encoding="utf-8"))
                view = rebuild_view(engine, work, unit)
            else:
                rec, view = run_engine(engine, subset, unit, work)
                (work / "rec.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            status = "ok" if view is not None and not rec.get("timed_out") else "failed"
            record = {"engine": engine, "engine_version": ENGINE_VERSIONS[engine], "unit": unit["id"], "pages": unit["pages"], "status": status,
                      **{k: rec.get(k) for k in ("returncode", "elapsed_seconds", "timed_out", "peak_rss_mb", "network_suspected", "schema_errors")},
                      **{k: rec[k] for k in ("epubcheck_status", "epubcheck_errors", "epubcheck_warnings", "roundtrip_status", "ids_kept", "ids_expected",
                                             "pagebreaks_kept", "pagebreaks_expected", "review_required_blocks", "epub_bytes") if k in rec}}
            if status == "failed":
                record["error_tail"] = (rec.get("stderr_tail") or "")[-600:]
            records.append(record)
            row = {"engine": engine, "book": unit["book"]["book_id"], "split": unit["split"], "pages": len(unit["pages"]), "status": status,
                   "elapsed_seconds": rec.get("elapsed_seconds"), "peak_rss_mb": rec.get("peak_rss_mb"), "network_suspected": rec.get("network_suspected"),
                   "golden_verified": bool(golden and golden.get("verified")) if golden else None,
                   **{k: v for k, v in record.items() if k.startswith(("epubcheck_", "roundtrip_", "ids_", "pagebreaks_", "review_required", "epub_bytes"))}}
            if view is not None:
                (out / engine / unit["id"] / "view.json").write_text(json.dumps(view, ensure_ascii=False), encoding="utf-8")
                row.update(evaluate(view, src_text, g_units))
            rows.append(row)
            print(f"{engine:9} {unit['id']:22} {status:6} {rec.get('elapsed_seconds')}s rss={rec.get('peak_rss_mb')}MB "
                  f"recall={row.get('char_recall')} code_exact={row.get('code_exact')}/{row.get('code_gold_blocks')}", flush=True)
            if ns.smoke and engine == "native" and (status != "ok" or rec.get("schema_errors") or rec.get("returncode") not in (0, 2)):
                failures.append(f"{unit['id']}: status={status} rc={rec.get('returncode')} schema={rec.get('schema_errors')}")

    (out / "runs.json").write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    if ns.matrix:
        ns.matrix.mkdir(parents=True, exist_ok=True)
        keys = []
        for r in rows:
            keys += [k for k in r if k not in keys]
        with (ns.matrix / "matrix.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)
        (ns.matrix / "runs.json").write_text(json.dumps([{k: v for k, v in r.items() if k != "error_tail"} | ({"error_tail_redacted": True} if "error_tail" in r else {}) for r in records], ensure_ascii=False, indent=1), encoding="utf-8")
    if failures:
        print("SMOKE FAILURES:\n - " + "\n - ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
