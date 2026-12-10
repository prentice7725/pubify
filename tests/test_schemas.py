"""Schema contract tests (review v0.2 R-02, R-03, R-04, R-06, R-10)."""
from __future__ import annotations

import copy

import pytest
from jsonschema import Draft202012Validator

from techbook import schemas
from tests.conftest import load_example

SCHEMA_NAMES = ["common", "preflight", "book-ir", "run-status", "benchmark-selection", "reader-check"]


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_schema_is_valid_draft_2020_12(name):
    Draft202012Validator.check_schema(schemas.load_schema(name))


@pytest.mark.parametrize(
    "schema_name,example",
    [
        ("book-ir", "book-ir.minimal.json"),
        ("run-status", "run-status.preview.json"),
        ("run-status", "run-status.verified.json"),
        ("benchmark-selection", "benchmark-selection.example.json"),
    ],
)
def test_valid_examples_pass(schema_name, example):
    assert schemas.errors(schema_name, load_example(example)) == []


def _mutated(example, fn):
    doc = copy.deepcopy(load_example(example))
    fn(doc)
    return doc


def _code_block(doc):
    return next(b for b in doc["blocks"] if b["kind"] == "code")


def _set(path_fn):
    return path_fn


INVALID_IR = {
    "byte_exact_without_source_hash": lambda d: _code_block(d)["content"].update(evidence_grade="byte_exact_source"),
    "code_missing_logical_text": lambda d: _code_block(d)["content"].pop("logical_text"),
    "unknown_evidence_grade": lambda d: _code_block(d)["content"].update(evidence_grade="exact"),
    "block_pass_without_checks": lambda d: d["blocks"][0]["qa"].update(status="PASS", checks=[]),
    "block_pass_with_review_check": lambda d: d["blocks"][3]["qa"]["checks"].append({"rule": "x", "status": "REVIEW_REQUIRED"}),
    "continuation_without_evidence": lambda d: d["blocks"][1]["links"].pop("continuation_evidence"),
    "no_source_spans": lambda d: d["blocks"][0].update(source_spans=[]),
    "bbox_wrong_arity": lambda d: d["blocks"][0]["source_spans"][0].update(bbox=[1, 2, 3]),
    "negative_page_index": lambda d: d["blocks"][0]["source_spans"][0].update(page_index=-1),
    "bad_rotation": lambda d: d["pages"][0].update(rotation=45),
    "missing_printed_label_key": lambda d: d["pages"][0].pop("printed_page_label"),
    "table_without_crop": lambda d: d["blocks"][3]["content"].pop("crop_asset_id"),
    "unknown_block_kind": lambda d: d["blocks"][0].update(kind="sidebar"),
}


@pytest.mark.parametrize("case", sorted(INVALID_IR))
def test_book_ir_rejects(case):
    doc = _mutated("book-ir.minimal.json", INVALID_IR[case])
    assert schemas.errors("book-ir", doc), f"{case} should be rejected"


INVALID_STATUS = {
    "verified_with_unevaluated_fidelity": lambda d: d["fidelity"].update(status="NOT_EVALUATED"),
    "verified_with_open_critical": lambda d: d["fidelity"].update(open_critical_issues=1),
    "verified_with_conformance_not_run": lambda d: d["conformance"].update(status="NOT_RUN"),
    "verified_but_partial": lambda d: d["execution"].update(status="PARTIAL"),
    "book_label_but_not_verified": lambda d: d.update(verified=False),
    "reader_pass_without_device": lambda d: d["reader"].pop("device"),
    "fidelity_pass_without_scope": lambda d: d["fidelity"].pop("scope"),
    "failed_execution_exit_0": lambda d: (d["execution"].update(status="FAILED"), d.update(verified=False, artifact_label="none")),
    "unknown_exit_code": lambda d: d.update(exit_code=1),
}


@pytest.mark.parametrize("case", sorted(INVALID_STATUS))
def test_run_status_rejects(case):
    doc = _mutated("run-status.verified.json", INVALID_STATUS[case])
    assert schemas.errors("run-status", doc), f"{case} should be rejected"


def test_benchmark_rejects_unknown_split():
    doc = _mutated("benchmark-selection.example.json", lambda d: d["books"][0]["ranges"][0].update(split="train"))
    assert schemas.errors("benchmark-selection", doc)
