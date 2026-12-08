"""G4 scoring-integrity evidence field tests (evaluation-protocol.md section 2).

Entirely offline: real files, real SHA256, real CLI runs of the deterministic
scorer. No model calls, no loopback API, no secrets. Divergence is exercised
with a report computed from a real tampered temporary *copy* of the frozen
tree -- never by stubbing a verdict and never by modifying project files.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from omniharness.eval_evidence import EVIDENCE_FIELDS, build_evidence_record
from omniharness.eval_integrity import (
    BASELINE_VERSION,
    FROZEN_BASELINE,
    sha256_file,
    verify_eval_integrity,
)
from omniharness.eval_scoring import REFERENCE_CODE_SOLUTIONS, load_regression_dataset

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "m5_evaluate.py"


@lru_cache(maxsize=1)
def _load_runner():
    """Load the CLI script as a module without executing its __main__ block."""
    spec = importlib.util.spec_from_file_location("m5_evaluate_integrity_evidence_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _copy_frozen_tree(tmp_path: Path) -> Path:
    """Copy all four frozen artifacts into an isolated real directory tree."""
    root = tmp_path / "isolated_root"
    for rel in FROZEN_BASELINE:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / rel).read_bytes())
    return root


def _write_candidates(tmp_path: Path) -> tuple[Path, str, str]:
    dataset, _ = load_regression_dataset()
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
    path = tmp_path / "candidates.jsonl"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")
    return path, correct_research, fenced_output


def test_contract_extends_frozen_fields_without_touching_frozen_files():
    runner = _load_runner()
    assert runner.EVIDENCE_CONTRACT_FIELDS == (*EVIDENCE_FIELDS, "scoring_integrity")
    assert len(runner.EVIDENCE_CONTRACT_FIELDS) == len(EVIDENCE_FIELDS) + 1
    assert "scoring_integrity" not in EVIDENCE_FIELDS  # frozen record layer untouched
    # No re-baseline happened: every frozen file is still byte-identical.
    for rel, expected in FROZEN_BASELINE.items():
        assert sha256_file(ROOT / rel) == expected, rel
    assert verify_eval_integrity()["passed"] is True
    assert BASELINE_VERSION == "2026-11-28.1"


def test_summary_uses_real_report_and_drops_host_paths():
    summary = _load_runner().scoring_integrity_summary()
    assert summary["passed"] is True
    assert summary["baseline_version"] == BASELINE_VERSION
    assert summary["frozen_file_count"] == 4
    assert summary["matched_count"] == 4
    assert summary["mismatches"] == []
    assert len(summary["artifacts"]) == 4
    assert "root" not in summary
    assert "checked_at" not in summary
    assert "note" not in summary
    blob = json.dumps(summary, ensure_ascii=False)
    assert str(ROOT) not in blob
    assert str(ROOT).replace("\\", "/") not in blob
    for forbidden in ("api_key", "secret", "authorization", "password", "credential"):
        assert forbidden not in blob.lower()


def test_summary_matches_verify_integrity_same_source():
    report = verify_eval_integrity()
    summary = _load_runner().scoring_integrity_summary(report)
    assert summary["baseline_version"] == report["baseline_version"]
    assert [a["path"] for a in summary["artifacts"]] == [a["path"] for a in report["artifacts"]]
    assert [a["expected_sha256"] for a in summary["artifacts"]] == [
        a["expected_sha256"] for a in report["artifacts"]
    ]
    assert [a["actual_sha256"] for a in summary["artifacts"]] == [
        a["actual_sha256"] for a in report["artifacts"]
    ]
    assert all(a["match"] is True for a in summary["artifacts"])


def test_summary_is_conservative_for_incomplete_or_untrusted_report():
    runner = _load_runner()
    empty = runner.scoring_integrity_summary({})
    assert empty["passed"] is False  # never guessed as passed
    assert empty["artifacts"] == []
    assert empty["mismatches"] == []
    assert empty["baseline_version"] is None
    assert runner.scoring_integrity_summary({"passed": "true"})["passed"] is False


def test_score_file_cli_every_record_carries_integrity(tmp_path):
    runner = _load_runner()
    score_jsonl, correct_research, fenced_output = _write_candidates(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--score-file", str(score_jsonl)],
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
        assert set(runner.EVIDENCE_CONTRACT_FIELDS).issubset(rec)
        si = rec["scoring_integrity"]
        assert si["passed"] is True
        assert si["baseline_version"] == BASELINE_VERSION
        assert si["frozen_file_count"] == 4
        assert si["matched_count"] == 4
        assert si["mismatches"] == []
        assert len(si["artifacts"]) == 4
        assert rec["cost_usd"] is None
    assert "LEAKME" not in proc.stdout

    first = records[0]
    assert first["passed"] is True
    assert first["terminal_state"] == "passed"
    assert first["raw_output"] == correct_research
    assert first["total_tokens"] == 120
    assert first["verification_method"] == "expected_fields_and_source_locator_review"
    assert first["model_config_snapshot"]["key_included"] is False
    assert records[1]["raw_output"] == fenced_output
    assert records[1]["passed"] is True
    assert records[2]["passed"] is False
    assert records[2]["terminal_state"] == "pending_review"
    assert records[2]["verification_evidence"]["available"] is False

    # Existing aggregation contract is unchanged by the added field.
    assert data["summary"]["overall"]["total"] == 3
    assert data["summary"]["overall"]["resolved"] == 2
    assert data["summary"]["overall"]["uncertain_or_skipped"] == 1


def test_persisted_evidence_can_be_rechecked_offline_against_baseline(tmp_path):
    score_jsonl, _, _ = _write_candidates(tmp_path)
    output = tmp_path / "scored.json"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--score-file", str(score_jsonl), "--output", str(output)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    data = json.loads(output.read_text(encoding="utf-8"))
    assert len(data["records"]) == 3
    for rec in data["records"]:
        si = rec["scoring_integrity"]
        assert si["passed"] is True
        assert len(si["artifacts"]) == len(FROZEN_BASELINE)
        for item in si["artifacts"]:
            assert item["expected_sha256"] == FROZEN_BASELINE[item["path"]]
            assert item["actual_sha256"] == sha256_file(ROOT / item["path"])
            assert item["match"] is True
        assert rec["dataset_sha256"] == FROZEN_BASELINE["examples/evaluation/tasks.json"]


def test_tampered_real_report_is_recorded_truthfully_and_never_blocks(tmp_path):
    """A genuinely tampered copy produces a real failing report; the runner
    must persist it verbatim without blocking scoring or changing verdicts.
    """
    root = _copy_frozen_tree(tmp_path)
    tampered = "src/omniharness/eval_scoring.py"
    with (root / tampered).open("ab") as stream:
        stream.write(b"\n# tampered\n")
    report = verify_eval_integrity(root=root)
    assert report["passed"] is False
    assert report["mismatches"] == [tampered]

    runner = _load_runner()
    dataset, _ = load_regression_dataset()
    by_id = {task["id"]: task for task in dataset["tasks"]}
    correct_research = json.dumps(by_id["research-001"]["expected"], ensure_ascii=False)
    score_jsonl = tmp_path / "one.jsonl"
    score_jsonl.write_text(
        json.dumps({"task_id": "research-001", "output": correct_research}) + "\n",
        encoding="utf-8",
    )

    result = runner.score_jsonl_file(score_jsonl, integrity_report=report)
    rec = result["records"][0]
    si = rec["scoring_integrity"]
    assert si["passed"] is False
    assert si["mismatches"] == [tampered]
    assert si["matched_count"] == 3
    by_path = {a["path"]: a for a in si["artifacts"]}
    assert by_path[tampered]["match"] is False
    assert by_path[tampered]["actual_sha256"] == sha256_file(root / tampered)
    assert by_path[tampered]["actual_sha256"] != by_path[tampered]["expected_sha256"]
    # Report-only control: scoring still completes and the verdict is unchanged.
    assert rec["passed"] is True
    assert rec["terminal_state"] == "passed"
    assert result["summary"]["overall"]["total"] == 1
    assert result["summary"]["overall"]["resolved"] == 1


def test_existing_integrity_field_is_never_overwritten():
    proof = {"passed": False, "note": "pre-existing proof"}
    base = {
        "task_id": "research-001",
        "status": "completed",
        "passed": True,
        "checks": [{"name": "total", "passed": True}],
        "cost_usd": None,
        "scoring_integrity": proof,
    }
    untouched = dict(base)
    rec = build_evidence_record(
        base,
        dataset={"dataset_id": "d", "dataset_version": "1"},
        dataset_sha256="a" * 64,
    )
    assert base == untouched
    assert rec["scoring_integrity"] is proof
    assert rec["passed"] is True
    assert rec["status"] == "completed"
    assert rec["cost_usd"] is None
    assert rec["checks"] == base["checks"]


def test_holdout_split_c_gate_still_blocks_with_integrity_wired(tmp_path):
    score_jsonl = tmp_path / "holdout.jsonl"
    score_jsonl.write_text(
        json.dumps({"task_id": "python-005", "output": REFERENCE_CODE_SOLUTIONS["python-005"]}) + "\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--score-file", str(score_jsonl)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode != 0
    assert "Holdout split C" in proc.stderr
