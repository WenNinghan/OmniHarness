"""G4 evidence-record contract tests (evaluation-protocol.md section 2).

Purely offline: no model calls, no loopback API, no secrets. The --score-file
invocation is a real CLI run of the deterministic scorer, not a mock.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from omniharness.eval_evidence import (
    EVIDENCE_FIELDS,
    build_evidence_record,
    failure_reason_for,
    sanitize_model_snapshot,
    terminal_state_for,
    total_tokens_for,
)
from omniharness.eval_scoring import REFERENCE_CODE_SOLUTIONS, load_regression_dataset

ROOT = Path(__file__).resolve().parents[1]
DATASET = {"dataset_id": "omniharness-m0-regression-20", "dataset_version": "1.0.0"}
SHA = "a" * 64
TASK = {
    "id": "research-001",
    "category": "research",
    "verification_method": {"type": "expected_fields_and_source_locator_review"},
}


def test_build_evidence_record_adds_full_contract_without_overwriting_judgment():
    base = {
        "task_id": "research-001",
        "split": "A",
        "status": "completed",
        "passed": True,
        "checks": [{"name": "total", "passed": True}],
        "cost_usd": None,
        "condition": "model-x",
        "input_tokens": 100,
        "output_tokens": 25,
        "repeat": 2,
    }
    untouched = dict(base)
    rec = build_evidence_record(
        base,
        dataset=DATASET,
        dataset_sha256=SHA,
        task=TASK,
        raw_output="RAW OUTPUT",
        grade_result={"task_id": "research-001", "passed": True, "checks": base["checks"]},
        candidate_id="cand-1",
        parent_candidate_id="cand-0",
    )

    assert set(EVIDENCE_FIELDS).issubset(rec)
    # The caller's dict must not be mutated and judgment values stay verbatim.
    assert base == untouched
    for key in ("status", "passed", "checks", "cost_usd", "condition", "input_tokens", "output_tokens", "repeat"):
        assert rec[key] == base[key]

    assert rec["dataset_id"] == "omniharness-m0-regression-20"
    assert rec["dataset_version"] == "1.0.0"
    assert rec["dataset_sha256"] == SHA
    assert rec["candidate_id"] == "cand-1"
    assert rec["parent_candidate_id"] == "cand-0"
    assert rec["verification_method"] == "expected_fields_and_source_locator_review"
    assert rec["verification_evidence"]["available"] is True
    assert rec["verification_evidence"]["checks"] == base["checks"]
    assert rec["raw_output"] == "RAW OUTPUT"
    assert rec["terminal_state"] == "passed"
    assert rec["failure_reason"] is None
    assert rec["total_tokens"] == 125
    assert rec["cost_usd"] is None
    assert rec["model_config_snapshot"]["key_included"] is False
    assert rec["model_config_snapshot"]["temperature"] is None
    assert rec["model_config_snapshot"]["parameters"] is None
    assert rec["started_at"] is None
    assert rec["finished_at"] is None
    assert rec["duration_seconds"] is None
    assert rec["recorded_at"].endswith("+00:00")


def test_unknown_values_stay_null_and_are_never_invented():
    rec = build_evidence_record(
        {"task_id": "research-001", "status": "uncertain", "passed": False, "cost_usd": None},
        dataset=DATASET,
        dataset_sha256=SHA,
        task=TASK,
        grade_result=None,
    )
    assert rec["cost_usd"] is None  # never 0
    assert rec["total_tokens"] is None
    assert rec["parent_candidate_id"] is None
    assert rec["candidate_id"] is None
    assert rec["started_at"] is None
    assert rec["finished_at"] is None
    assert rec["raw_output"] is None  # absent, not fabricated
    assert rec["verification_evidence"]["available"] is False
    assert rec["terminal_state"] == "pending_review"
    assert "grade_evidence=unavailable" in rec["failure_reason"]


@pytest.mark.parametrize(
    "inp,out,expected",
    [
        (10, 5, 15),
        (0, 0, 0),
        (None, 5, None),
        (10, None, None),
        (True, 5, None),
        (10, False, None),
        (-1, 5, None),
        ("10", 5, None),
        (10, 1.5, None),
    ],
)
def test_total_tokens_only_when_both_values_are_known(inp, out, expected):
    assert total_tokens_for(inp, out) == expected


def test_sanitize_model_snapshot_strips_credential_like_keys():
    raw = {
        "model_config_id": "m1",
        "api_key": "LEAKME",
        "secret_ref": "s3cr3t",
        "Authorization": "Bearer xyz",
        "temperature": 0.2,
    }
    cleaned = sanitize_model_snapshot(raw)
    assert cleaned == {"model_config_id": "m1", "temperature": 0.2}
    assert sanitize_model_snapshot(None) == {}
    assert sanitize_model_snapshot("not-a-dict") == {}

    rec = build_evidence_record(
        {"task_id": "research-001", "status": "completed", "passed": False},
        dataset=DATASET,
        dataset_sha256=SHA,
        task=TASK,
        model_config_snapshot=raw,
    )
    blob = json.dumps(rec, ensure_ascii=False)
    assert "LEAKME" not in blob
    assert "s3cr3t" not in blob
    assert "Bearer" not in blob
    assert rec["model_config_snapshot"]["key_included"] is False
    assert rec["model_config_snapshot"]["model_config_id"] == "m1"


@pytest.mark.parametrize(
    "status,passed,expected",
    [
        ("completed", True, "passed"),
        ("completed", False, "failed"),
        ("resolved", True, "passed"),
        ("failed", False, "failed"),
        ("uncertain", True, "pending_review"),  # must never be guessed as passed
        ("pending_review", True, "pending_review"),
        ("paused", True, "pending_review"),
        ("cancelled", False, "interrupted"),
        ("interrupted", False, "interrupted"),
        ("skipped", False, "skipped"),
        ("some-unknown-status", True, "pending_review"),
        (None, True, "pending_review"),
        ("", True, "pending_review"),
    ],
)
def test_terminal_state_is_conservative(status, passed, expected):
    assert terminal_state_for(status, passed) == expected


def test_failure_reason_uses_observed_facts_only():
    assert failure_reason_for(status="completed", passed=True) is None
    reason = failure_reason_for(
        status="completed",
        passed=False,
        checks=[{"name": "total", "passed": False}, {"name": "unit", "passed": True}],
        review_status="INVALID_OUTPUT",
    )
    assert "terminal_state=failed" in reason
    assert "failed_checks=total" in reason
    assert "unit" not in reason
    assert "review_status=INVALID_OUTPUT" in reason
    unknown = failure_reason_for(status="uncertain", passed=False, grade_available=False)
    assert "pending_review" in unknown
    assert "grade_evidence=unavailable" in unknown


def test_score_file_cli_emits_full_evidence_contract(tmp_path):
    dataset, sha = load_regression_dataset()
    by_id = {task["id"]: task for task in dataset["tasks"]}
    correct_research = json.dumps(by_id["research-001"]["expected"], ensure_ascii=False)
    ref_code = REFERENCE_CODE_SOLUTIONS["python-001"]
    fenced_output = f"前置说明\n```python\n{ref_code}\n```"
    entries = [
        {
            "task_id": "research-001",
            "output": correct_research,
            "condition": "m1",
            "input_tokens": 100,
            "output_tokens": 20,
            "model_config_snapshot": {"model_config_id": "m1", "api_key": "LEAKME"},
        },
        {"task_id": "python-001", "output": fenced_output, "status": "completed"},
        {"task_id": "research-002", "status": "uncertain", "output": "partial output"},
    ]
    score_jsonl = tmp_path / "candidates.jsonl"
    score_jsonl.write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "m5_evaluate.py"), "--score-file", str(score_jsonl)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    data = json.loads(proc.stdout)
    records = data["records"]
    assert len(records) == 3

    for rec in records:
        assert set(EVIDENCE_FIELDS).issubset(rec)
        assert rec["dataset_id"] == dataset["dataset_id"]
        assert rec["dataset_version"] == dataset["dataset_version"]
        assert rec["dataset_sha256"] == sha
        assert rec["cost_usd"] is None  # unknown cost stays null
    assert "LEAKME" not in json.dumps(data, ensure_ascii=False)

    first = records[0]
    assert first["passed"] is True
    assert first["terminal_state"] == "passed"
    assert first["failure_reason"] is None
    assert first["raw_output"] == correct_research
    assert first["total_tokens"] == 120
    assert first["verification_method"] == "expected_fields_and_source_locator_review"
    assert first["verification_evidence"]["available"] is True
    assert first["model_config_snapshot"]["key_included"] is False

    second = records[1]
    assert second["raw_output"] == fenced_output  # original output, not the extracted code
    assert "```python" in second["raw_output"]
    assert second["passed"] is True
    assert second["verification_method"] == "python_assertions"

    third = records[2]
    assert third["passed"] is False
    assert third["terminal_state"] == "pending_review"
    assert third["raw_output"] == "partial output"
    assert third["verification_evidence"]["available"] is False
    assert "grade_evidence=unavailable" in third["failure_reason"]

    # Existing aggregation contract is unchanged by the added fields.
    assert data["summary"]["overall"]["total"] == 3
    assert data["summary"]["overall"]["resolved"] == 2
    assert data["summary"]["overall"]["uncertain_or_skipped"] == 1


def test_score_file_cli_still_blocks_holdout_split_c(tmp_path):
    score_jsonl = tmp_path / "holdout.jsonl"
    score_jsonl.write_text(
        json.dumps({"task_id": "python-005", "output": REFERENCE_CODE_SOLUTIONS["python-005"]}) + "\n",
        encoding="utf-8",
    )
    blocked = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "m5_evaluate.py"), "--score-file", str(score_jsonl)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert blocked.returncode != 0
    assert "Holdout split C" in blocked.stderr
