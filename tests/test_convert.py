"""`techbook convert`: writers, EPUBCheck, round trip, overrides, status axes (M0c)."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile

import pytest

from techbook import exitcodes, schemas
from techbook.convert import DEFAULT_PANDOC, OverrideError, apply_overrides, convert
from techbook.engines.native import extract
from techbook.qa.checks import epubcheck_available
from techbook.convert import epub_path
from tests.fixtures.synthetic.make_fixtures import YAML_LINES

needs_epubcheck = pytest.mark.skipif(not epubcheck_available(), reason="EPUBCheck not installed")
needs_pandoc = pytest.mark.skipif(DEFAULT_PANDOC is None or not DEFAULT_PANDOC.is_file(), reason="pandoc not installed")


def _load(d, name):
    return json.loads((d / name).read_text(encoding="utf-8"))


def _xhtml(epub) -> str:
    with zipfile.ZipFile(epub) as z:
        return "\n".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml") and not n.endswith("nav.xhtml"))


@needs_epubcheck
def test_direct_conversion_outputs_and_axes(synthetic_dir, tmp_path):
    out = tmp_path / "out"
    code = convert(synthetic_dir / "text_mixed.pdf", out, tables="native")
    assert code == exitcodes.REVIEW
    status, qa = _load(out, "run-status.json"), _load(out, "qa-report.json")
    assert schemas.errors("run-status", status) == [] and schemas.errors("qa-report", qa) == []
    assert status["execution"]["status"] == "COMPLETE" and status["conformance"]["status"] == "PASS"
    assert status["fidelity"]["status"] == "NOT_EVALUATED" and status["reader"]["status"] == "NOT_TESTED"
    assert status["verified"] is False and status["artifact_label"] == "preview"
    assert qa["epubcheck"]["errors"] == 0 and qa["roundtrip"]["status"] == "PASS"
    assert qa["roundtrip"]["code_exact_by_id"] == qa["roundtrip"]["code_blocks"] == 1
    assert qa["input"]["unchanged"] is True
    assert (out / "review" / "index.html").exists()
    with zipfile.ZipFile(epub_path(out)) as z:
        first = z.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
    content = _xhtml(epub_path(out))
    text = re.sub(r"</?span[^>]*>", "", content)  # code lines are spans (ADR-027); the text between them is the code
    assert "\n".join(YAML_LINES) in text.replace("&quot;", '"')  # indentation survives into the EPUB


def test_direct_writer_is_deterministic(synthetic_dir, tmp_path):
    digests = []
    for n in range(2):
        out = tmp_path / f"o{n}"
        convert(synthetic_dir / "text_mixed.pdf", out, epubcheck=False, tables="native")
        digests.append(hashlib.sha256((epub_path(out)).read_bytes()).hexdigest())
    assert digests[0] == digests[1]


@needs_epubcheck
@needs_pandoc
def test_pandoc_writer_keeps_code_text(synthetic_dir, tmp_path):
    out = tmp_path / "p"
    assert convert(synthetic_dir / "text_mixed.pdf", out, writer="pandoc", tables="native") == exitcodes.REVIEW
    qa = _load(out, "qa-report.json")
    assert qa["epubcheck"]["status"] == "PASS" and qa["roundtrip"]["status"] == "PASS"
    rt = qa["roundtrip"]
    assert rt["code_exact_by_id"] + rt["code_exact_by_content"] == rt["code_blocks"]


def test_input_failure_exit_3(synthetic_dir, tmp_path):
    out = tmp_path / "bad"
    assert convert(synthetic_dir / "not_a_pdf.pdf", out) == exitcodes.INPUT_FAILURE
    status = _load(out, "run-status.json")
    assert status["execution"]["status"] == "FAILED" and schemas.errors("run-status", status) == []


def _code_block(ir):
    return next(b for b in ir["blocks"] if b["kind"] == "code")


def test_overrides_apply_and_keep_a_ledger(synthetic_dir):
    ir = extract(synthetic_dir / "text_mixed.pdf", [0])["ir"]
    block = _code_block(ir)
    fixed = "apiVersion: apps/v1\nkind: Deployment\n"
    ov = {"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": ir["document"]["source_sha256"],
          "overrides": [{"id": "ov-1", "block_id": block["id"], "action": "replace_code", "logical_text": fixed, "reason": "test", "author": "tester"}]}
    ledger = apply_overrides(ir, ov)
    assert block["content"]["logical_text"] == fixed and block["content"]["evidence_grade"] == "logical_reviewed"
    assert block["provenance"]["override_id"] == "ov-1" and block["qa"]["status"] == "PASS"
    assert ledger[0]["before"]["content"]["logical_text"].startswith("apiVersion: apps/v1\nkind: Deployment\nmetadata:")
    assert schemas.errors("book-ir", ir) == []


def test_overrides_for_another_pdf_are_rejected(synthetic_dir):
    ir = extract(synthetic_dir / "text_mixed.pdf", [0])["ir"]
    ov = {"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": "f" * 64,
          "overrides": [{"id": "ov-1", "block_id": _code_block(ir)["id"], "action": "drop", "reason": "x", "author": "y"}]}
    with pytest.raises(OverrideError):
        apply_overrides(ir, ov)


@needs_epubcheck
def test_convert_with_overrides_file(synthetic_dir, tmp_path):
    ir = extract(synthetic_dir / "text_mixed.pdf")["ir"]
    para = next(b for b in ir["blocks"] if b["kind"] == "paragraph")
    ov_path = tmp_path / "ov.json"
    ov_path.write_text(json.dumps({"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": ir["document"]["source_sha256"],
                                   "overrides": [{"id": "ov-p", "block_id": para["id"], "action": "replace_text", "text": "Corrected paragraph.", "reason": "typo", "author": "tester"}]}),
                       encoding="utf-8")
    out = tmp_path / "ov"
    assert convert(synthetic_dir / "text_mixed.pdf", out, overrides=ov_path, tables="native") == exitcodes.REVIEW
    qa = _load(out, "qa-report.json")
    assert qa["overrides_applied"][0]["override_id"] == "ov-p"
    assert "Corrected paragraph." in _xhtml(epub_path(out))


def test_crop_without_text_leaves_out_the_text_over_a_photo(tmp_path):
    """A figure marked without_text is cut from a render without the page's text objects;
    the source is not changed and other crops of the page still show the text
    (TR-M1B-PHOTOTEXT REQ-02)."""
    import io

    from PIL import Image
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    from techbook.publish.xhtml import _Cropper

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.drawImage(ImageReader(Image.new("RGB", (100, 100), (240, 240, 240))), 0, 0, 595, 842)
    c.setFont("Helvetica-Bold", 40)
    c.drawString(60, 700, "RECIPE TITLE")
    c.showPage()
    c.save()
    pdf = tmp_path / "photo.pdf"
    pdf.write_bytes(buf.getvalue())
    before = pdf.read_bytes()

    def dark(png: bytes) -> int:
        return sum(1 for v in Image.open(io.BytesIO(png)).convert("L").tobytes() if v < 100)

    box = [40, 90, 400, 160]  # canonical (top-left) box around the title
    cropper = _Cropper(pdf, {})
    with_text = dark(cropper.crop(0, box))
    without = dark(cropper.crop(0, box, without_text=True))
    again = dark(cropper.crop(0, box))
    cropper.close()
    assert with_text > 500 and without == 0 and again == with_text
    assert pdf.read_bytes() == before


def test_raster_diagram_and_continuous_tone_crop(tmp_path):
    import io
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    from techbook.publish.xhtml import _Cropper

    pdf = tmp_path / "raster.pdf"
    diagram = Image.new("RGB", (128, 128), "white")
    ImageDraw.Draw(diagram).rectangle((20, 20, 100, 90), outline="black", width=2)
    gradient = Image.new("RGB", (128, 128))
    gradient.putdata([(x * 2, y * 2, 90) for y in range(128) for x in range(128)])
    doc = canvas.Canvas(str(pdf), pagesize=(128, 128))
    for image in (diagram, gradient):
        doc.drawImage(ImageReader(image), 0, 0, 128, 128)
        doc.showPage()
    doc.save()
    cropper = _Cropper(pdf, {})
    try:
        formats = [Image.open(io.BytesIO(cropper.crop(i, [0, 0, 128, 128], photo=True))).format for i in range(2)]
    finally:
        cropper.close()
    assert formats == ["PNG", "JPEG"]
