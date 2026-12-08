"""Tests for G4/G6 candidate contract and G5 read-only strategy advisor."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from omniharness.eval_candidate import (
    CANDIDATE_PROFILES,
    build_candidate_prompt,
    candidate_profile_sha256,
)
from omniharness.eval_integrity import verify_eval_integrity
from omniharness.eval_scoring import DATASET_SPLITS
from omniharness.strategy_advisor import (
    ADVISOR_ARCHIVE_RELATIVE_PATH,
    STRATEGY_IDS,
    build_advisor_report,
    compute_g5_metrics,
    run_same_budget_comparison,
    sanitize_advisor_attempt,
)


def _synthetic_task(*, category: str) -> dict:
    base_input = (
        {
            "prompt": "计算节点总额并给出出处。",
            "source_documents": [
                {
                    "document_id": "SYN-1",
                    "title": "合成表",
                    "lines": [{"line": 1, "text": "数值 10。"}],
                }
            ],
        }
        if category == "research"
        else {
            "prompt": "修复函数返回逻辑。",
            "filename": "cand.py",
            "constraints": ["保持签名不变"],
            "source_code": "def f(x):\n    return x\n",
        }
    )
    task = {
        "id": "research-001" if category == "research" else "python-001",
        "category": category,
        "language": "python" if category == "code" else None,
        "input": base_input,
        "acceptance_criteria": ["CANARY_CRITERIA_SECRET_999"],
        "verification_method": {"type": "test", "instructions": "CANARY_INSTR_SECRET_888"},
        "expected": {"secret_answer": "CANARY_EXPECTED_SECRET_777"},
    }
    return task


def test_candidate_prompt_firewall_blocks_expected_and_rubrics_for_all_profiles():
    for profile in CANDIDATE_PROFILES:
        for category in ("research", "code"):
            prompt = build_candidate_prompt(_synthetic_task(category=category), profile=profile)
            for canary in ("CANARY_CRITERIA_SECRET_999", "CANARY_INSTR_SECRET_888", "CANARY_EXPECTED_SECRET_777"):
                assert canary not in prompt
    assert candidate_profile_sha256("baseline") != candidate_profile_sha256("omniharness-rc1")
    assert verify_eval_integrity()["passed"] is True


def test_sanitize_advisor_attempt_drops_holdout_split_c_and_raw_secrets():
    holdout_task = DATASET_SPLITS["C"][0]
    assert (
        sanitize_advisor_attempt(
            {"task_id": holdout_task, "split": "C", "passed": True, "raw_output": "secret"},
            campaign_id="c-leak",
        )
        is None
    )
    # Even if caller lies about split label, canonical TASK_TO_SPLIT catches C tasks.
    assert sanitize_advisor_attempt({"task_id": holdout_task, "split": "B", "passed": True}) is None

    kept = sanitize_advisor_attempt(
        {
            "task_id": DATASET_SPLITS["A"][0],
            "split": "A",
            "category": "research",
            "repeat": 1,
            "status": "completed",
            "terminal_state": "passed",
            "passed": True,
            "input_tokens": 120,
            "output_tokens": 80,
            "duration_seconds": 4.5,
            "cost_usd": None,
            "raw_output": "RAW_OUTPUT_SHOULD_BE_STRIPPED",
            "verification_evidence": {"expected_detail": "SECRET_EVIDENCE"},
            "model_config_snapshot": {
                "model_config_id": "m-1",
                "model_name": "glm-5.3-flash",
                "base_url": "https://private.example/v1",
                "candidate_profile": "omniharness-rc1",
            },
            "checks": [{"name": "status", "passed": True, "detail": "SECRET_DETAIL"}],
        },
        campaign_id="camp-1",
    )
    assert kept is not None
    assert kept["arm_id"] == "glm-5.3-flash::omniharness-rc1"
    assert kept["total_tokens"] == 200
    assert kept["cost_usd"] is None
    serialized = json.dumps(kept, ensure_ascii=False)
    for leaked in ("RAW_OUTPUT_SHOULD_BE_STRIPPED", "SECRET_EVIDENCE", "SECRET_DETAIL", "private.example"):
        assert leaked not in serialized


def _make_attempt(arm_model: str, profile: str, task_id: str, split: str, category: str, repeat: int, passed: bool, tokens: int, dur: float, *, status: str = "completed", failed_checks: list[str] | None = None) -> dict:
    return {
        "campaign_id": f"{arm_model}-{profile}-{split}",
        "arm_id": f"{arm_model}::{profile}",
        "model_config_id": f"id-{arm_model}",
        "model_name": arm_model,
        "candidate_profile": profile,
        "candidate_id": None,
        "task_id": task_id,
        "split": split,
        "category": category,
        "repeat": repeat,
        "status": status,
        "terminal_state": "passed" if passed else "failed",
        "passed": passed,
        "input_tokens": tokens // 4,
        "output_tokens": tokens - (tokens // 4),
        "total_tokens": tokens,
        "duration_seconds": dur,
        "cost_usd": None,
        "error_kind": None if status == "completed" else "RunTimeout",
        "failed_check_names": failed_checks or ([] if passed else ["status"]),
    }


def test_compute_g5_metrics_and_same_budget_five_strategies():
    records: list[dict] = []
    # Split A: 8 tasks -> baseline weak on research, strong on python; rc1 strong everywhere & compact.
    split_a_cats = {
        "research-001": "research",
        "research-002": "research",
        "research-003": "research",
        "research-004": "research",
        "python-001": "python",
        "python-002": "python",
        "typescript-001": "typescript",
        "typescript-002": "typescript",
    }
    for tid, cat in split_a_cats.items():
        # deepseek::baseline fails research & ts-002 (5/8? 3/8)
        ds_base_pass = cat == "python" or tid == "typescript-001"
        records.append(_make_attempt("deepseek-v4.1-flash", "baseline", tid, "A", cat, 1, ds_base_pass, 8000 if tid == "typescript-002" else 500, 3.0))
        # glm::baseline passes research-002 & python & ts-001 (4/8), ts-002 blows tokens
        glm_base_pass = tid in {"research-002", "python-001", "python-002", "typescript-001"}
        records.append(_make_attempt("glm-5.3-flash", "baseline", tid, "A", cat, 1, glm_base_pass, 50000 if tid == "typescript-002" else 400, 2.0, failed_checks=[] if glm_base_pass else ["json_parse"]))
        # glm::rc1 passes 7/8 with low tokens
        glm_rc1_pass = tid != "research-004"
        records.append(_make_attempt("glm-5.3-flash", "omniharness-rc1", tid, "A", cat, 1, glm_rc1_pass, 300, 1.5))

    # Split B: 6 tasks x 2 reps = 12 calls each arm
    split_b_cats = {
        "research-005": "research",
        "research-006": "research",
        "research-007": "research",
        "python-003": "python",
        "python-004": "python",
        "typescript-003": "typescript",
    }
    for rep in (1, 2):
        for tid, cat in split_b_cats.items():
            ds_pass = cat != "research"
            records.append(_make_attempt("deepseek-v4.1-flash", "baseline", tid, "B", cat, rep, ds_pass, 1500, 4.0))
            glm_b_pass = tid != "research-005" and tid != "research-007"
            records.append(_make_attempt("glm-5.3-flash", "baseline", tid, "B", cat, rep, glm_b_pass, 350, 2.0))
            records.append(_make_attempt("glm-5.3-flash", "omniharness-rc1", tid, "B", cat, rep, True, 250, 1.8))

    metrics = compute_g5_metrics(records)
    overall = metrics["overall"]
    assert overall["attempts"] == 60
    assert overall["repeat_trial_rate"] is not None and overall["repeat_trial_rate"] > 0
    assert overall["total_duration_seconds"] is not None and overall["total_duration_seconds"] > 0
    assert overall["avg_tokens_per_succeeded_task"]["effective_tokens_per_success"] is not None
    assert overall["invalid_action_ratio"] is not None and overall["invalid_action_ratio"] > 0

    comp = run_same_budget_comparison(records)
    assert comp["budget_calls"] == 12
    assert comp["same_budget_enforced"] is True
    assert [s["strategy_id"] for s in comp["strategies"]] == list(STRATEGY_IDS)
    for strat in comp["strategies"]:
        assert strat["calls_used"] == 12
        assert strat["missing_slots"] == 0
    by_id = {s["strategy_id"]: s for s in comp["strategies"]}
    assert by_id["baseline"]["passed"] == 6
    assert by_id["policy_memory"]["passed"] == 12
    assert by_id["policy_memory"]["effective_token_savings_vs_baseline_pct"] > 80.0
    assert by_id["ucb"]["calls_used"] == 12


def test_m5_strategy_compare_cli_excludes_split_c_and_builds_clean_archive(tmp_path):
    run_a = tmp_path / "runs" / "glm-rc1-split-A"
    run_b = tmp_path / "runs" / "glm-rc1-split-B"
    run_c = tmp_path / "runs" / "glm-rc1-split-C"
    for d in (run_a, run_b, run_c):
        d.mkdir(parents=True)

    a_rows = [
        {
            "task_id": tid,
            "split": "A",
            "category": "research" if tid.startswith("research") else ("python" if tid.startswith("python") else "typescript"),
            "repeat": 1,
            "status": "completed",
            "terminal_state": "passed",
            "passed": True,
            "input_tokens": 100,
            "output_tokens": 50,
            "duration_seconds": 1.2,
            "cost_usd": None,
            "raw_output": "DO_NOT_ARCHIVE",
            "model_config_snapshot": {
                "model_config_id": "m1",
                "model_name": "glm-5.3-flash",
                "candidate_profile": "omniharness-rc1",
            },
        }
        for tid in DATASET_SPLITS["A"]
    ]
    b_rows = [
        {
            "task_id": tid,
            "split": "B",
            "category": "research" if tid.startswith("research") else ("python" if tid.startswith("python") else "typescript"),
            "repeat": rep,
            "status": "completed",
            "terminal_state": "passed",
            "passed": True,
            "input_tokens": 120,
            "output_tokens": 60,
            "duration_seconds": 1.5,
            "cost_usd": None,
            "raw_output": "DO_NOT_ARCHIVE",
            "model_config_snapshot": {
                "model_config_id": "m1",
                "model_name": "glm-5.3-flash",
                "candidate_profile": "omniharness-rc1",
            },
        }
        for rep in (1, 2)
        for tid in DATASET_SPLITS["B"]
    ]
    c_row = {
        "task_id": DATASET_SPLITS["C"][0],
        "split": "C",
        "repeat": 1,
        "status": "completed",
        "passed": True,
        "input_tokens": 999,
        "output_tokens": 999,
    }
    (run_a / "results.jsonl").write_text("\n".join(json.dumps(r) for r in a_rows) + "\n", encoding="utf-8")
    (run_b / "results.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")
    (run_c / "results.jsonl").write_text(json.dumps(c_row) + "\n", encoding="utf-8")

    data_dir = tmp_path / "data"
    report_path = tmp_path / "report.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "scripts" / "m5_strategy_compare.py"),
            "--scan-dir",
            str(tmp_path / "runs"),
            "--data-dir",
            str(data_dir),
            "--output",
            str(report_path),
            "--require-integrity",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    archive_file = data_dir / ADVISOR_ARCHIVE_RELATIVE_PATH
    assert archive_file.is_file()
    archive_text = archive_file.read_text(encoding="utf-8")
    assert "DO_NOT_ARCHIVE" not in archive_text
    assert DATASET_SPLITS["C"][0] not in archive_text

    loaded = build_advisor_report(data_dir)
    assert loaded["archive_present"] is True
    assert loaded["archive_records_total"] == len(a_rows) + len(b_rows)
    assert loaded["metrics"]["arms"][0]["arm_id"] == "glm-5.3-flash::omniharness-rc1"
    assert loaded["metrics"]["arms"][0]["model_name"] == "glm-5.3-flash"
    assert loaded["governance"]["read_only"] is True
    assert loaded["governance"]["auto_applied"] is False
    assert loaded["governance"]["mutates_scheduler"] is False
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["governance"]["excluded_holdout_c_records"] == 1
    assert report["integrity"]["passed"] is True
