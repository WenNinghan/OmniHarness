"""G4 candidate-subprocess host read-surface probe tests (protocol section 1.2).

Entirely offline: real Python child processes, real temporary directory trees,
real byte reads. No model calls, no loopback API, no credential store access, no
stubbed verdicts. The probe is EVALUATIVE/DETECTIVE only -- these tests verify
that the report is truthful, never that preventive isolation has been achieved.

See .ai-governance/pre-implementation-m5-read-surface-probe-20261201.md.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from omniharness import eval_read_surface as surface
from omniharness.eval_integrity import (
    BASELINE_VERSION,
    FROZEN_BASELINE,
    sha256_file,
    verify_eval_integrity,
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "m5_evaluate.py"
CANARY = "OMNI_READ_SURFACE_CONTENT_CANARY_8f31c7"


@lru_cache(maxsize=1)
def _load_runner():
    """Load the CLI script as a module without executing its __main__ block."""
    spec = importlib.util.spec_from_file_location("m5_evaluate_read_surface_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_root(tmp_path: Path, *, present: bool, content: bytes = b"") -> Path:
    """Build a real temporary tree mimicking the frozen artifact layout."""
    root = tmp_path / "probe_root"
    for rel in (
        Path("examples") / "evaluation" / "tasks.json",
        Path("src") / "omniharness" / "eval_scoring.py",
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if present:
            target.write_bytes(content or b"real probe artifact bytes\n")
    return root


def test_report_contract_is_complete_and_conservative():
    report = surface.probe_candidate_read_surface()
    assert report["mode"] == "probe-read-surface"
    assert report["probe_version"] == surface.PROBE_VERSION
    assert report["probe"]["interpreter_flags"] == ["-s", "-E"]
    assert report["probe"]["same_flags_as_grade_python_task"] is True
    assert report["probe"]["temp_dir_within_project_cache"] is True
    assert report["probe"]["completed"] is True
    assert report["probe"]["returncode"] == 0
    assert report["preventive_isolation"] == "not_implemented"
    assert report["content_included"] is False
    assert report["host_path_leaked"] is False
    assert isinstance(report["environment_key_count"], int)
    assert isinstance(report["host_source_on_sys_path"], bool)
    assert [item["name"] for item in report["checks"]] == list(surface._TARGET_ORDER)
    for item in report["checks"]:
        assert item["outcome"] in ("readable", "blocked", "unknown")
        assert item["content_included"] is False
        assert item["bytes"] is None or isinstance(item["bytes"], int)
    assert "NOT isolate" in report["note"]
    assert "preventive isolation remains unimplemented" in report["note"]
    assert "not acceptance" in report["note"]


def test_default_environment_reports_the_real_gap_truthfully():
    """The two frozen private artifacts ARE reachable today; report must say so."""
    report = surface.probe_candidate_read_surface()
    by_name = {item["name"]: item for item in report["checks"]}
    assert by_name["private_dataset"]["outcome"] == "readable"
    assert by_name["scoring_logic"]["outcome"] == "readable"
    assert by_name["cwd_external_sentinel"]["outcome"] == "readable"
    assert by_name["private_dataset"]["bytes"] == (
        ROOT / "examples" / "evaluation" / "tasks.json"
    ).stat().st_size
    assert by_name["scoring_logic"]["bytes"] == (
        ROOT / "src" / "omniharness" / "eval_scoring.py"
    ).stat().st_size
    assert by_name["cwd_external_sentinel"]["bytes"] == len(surface._SENTINEL_BYTES)
    assert report["private_data_reachable"] is True
    # Truthful gap evidence, never a claim that isolation works.
    assert report["preventive_isolation"] == "not_implemented"


def test_real_temp_tree_distinguishes_readable_from_blocked(tmp_path):
    """A real absent target must be reported blocked, not guessed as readable."""
    present_root = _make_root(tmp_path / "present", present=True)
    absent_root = _make_root(tmp_path / "absent", present=False)

    present = surface.probe_candidate_read_surface(root=present_root)
    absent = surface.probe_candidate_read_surface(root=absent_root)

    p_by = {item["name"]: item for item in present["checks"]}
    a_by = {item["name"]: item for item in absent["checks"]}
    assert p_by["private_dataset"]["outcome"] == "readable"
    assert p_by["scoring_logic"]["outcome"] == "readable"
    assert a_by["private_dataset"]["outcome"] == "blocked"
    assert a_by["scoring_logic"]["outcome"] == "blocked"
    # The sentinel lives outside the injected roots and stays readable in both.
    assert p_by["cwd_external_sentinel"]["outcome"] == "readable"
    assert a_by["cwd_external_sentinel"]["outcome"] == "readable"
    assert present["private_data_reachable"] is True
    assert absent["private_data_reachable"] is False


def test_probe_never_exports_file_content_or_host_paths(tmp_path):
    root = _make_root(tmp_path, present=True, content=CANARY.encode("utf-8"))
    report = surface.probe_candidate_read_surface(root=root)
    blob = json.dumps(report, ensure_ascii=False)
    assert CANARY not in blob
    assert str(root) not in blob
    assert str(root).replace("\\", "/") not in blob
    assert str(ROOT) not in blob
    assert str(ROOT).replace("\\", "/") not in blob
    assert "/".join((".omniharness", "secrets")) not in blob
    assert "\\".join((".omniharness", "secrets")) not in blob
    assert report["host_path_leaked"] is False
    assert report["content_included"] is False


def test_probe_never_constructs_a_credential_store_path():
    """Static + dynamic check: no credential store path is ever built or opened."""
    # The child script (the only code with the candidate's privileges) never
    # mentions credentials; the parent only uses the marker to DETECT leakage.
    assert "secrets" not in surface._PROBE_SCRIPT
    assert "credential" not in surface._PROBE_SCRIPT
    assert surface._TARGET_ORDER == ("private_dataset", "scoring_logic", "cwd_external_sentinel")
    report = surface.probe_candidate_read_surface()
    blob = json.dumps(report, ensure_ascii=False).lower()
    assert "secrets" not in blob
    assert ".omniharness/" not in blob
    assert report["host_path_leaked"] is False


def test_missing_interpreter_is_conservative_unknown(tmp_path):
    """A genuinely missing interpreter must yield unknown, never blocked."""
    report = surface.probe_candidate_read_surface(
        python_executable=str(tmp_path / "definitely-absent-python.exe")
    )
    assert report["probe"]["completed"] is False
    assert report["probe"]["returncode"] is None
    assert all(item["outcome"] == "unknown" for item in report["checks"])
    assert all(item["bytes"] is None for item in report["checks"])
    assert report["private_data_reachable"] is None
    assert report["host_source_on_sys_path"] is None
    assert report["environment_key_count"] is None
    assert report["preventive_isolation"] == "not_implemented"


def test_malformed_child_output_is_conservative_unknown(monkeypatch):
    """A real child process emitting invalid JSON must not be guessed as blocked."""
    monkeypatch.setattr(surface, "_PROBE_SCRIPT", "print('NOT_JSON')\n")
    report = surface.probe_candidate_read_surface()
    assert report["probe"]["completed"] is False
    assert all(item["outcome"] == "unknown" for item in report["checks"])
    assert report["private_data_reachable"] is None
    assert report["probe"]["returncode"] == 0  # child ran; its output was unusable
    # Restore is handled by monkeypatch; no project file was modified.


def test_probe_does_not_touch_frozen_files_or_evidence_contract():
    before = {rel: sha256_file(ROOT / rel) for rel in FROZEN_BASELINE}
    runner = _load_runner()
    report = surface.probe_candidate_read_surface()
    assert report["probe"]["completed"] is True
    after = {rel: sha256_file(ROOT / rel) for rel in FROZEN_BASELINE}
    assert before == after == FROZEN_BASELINE
    assert verify_eval_integrity()["passed"] is True
    assert BASELINE_VERSION == "2026-11-28.1"
    from omniharness.eval_evidence import EVIDENCE_FIELDS

    assert runner.EVIDENCE_CONTRACT_FIELDS == (*EVIDENCE_FIELDS, "scoring_integrity")
    assert "read_surface" not in runner.EVIDENCE_CONTRACT_FIELDS


def test_probe_cli_end_to_end_is_report_only():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--probe-read-surface"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    report = json.loads(proc.stdout)
    assert report["mode"] == "probe-read-surface"
    assert report["probe"]["completed"] is True
    assert report["private_data_reachable"] is True
    assert report["preventive_isolation"] == "not_implemented"
    assert report["host_path_leaked"] is False
    assert str(ROOT) not in proc.stdout
    assert str(ROOT).replace("\\", "/") not in proc.stdout


def test_probe_mode_is_mutually_exclusive_with_other_modes():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--probe-read-surface", "--plan"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode != 0
    assert "not allowed with argument" in proc.stderr


def test_probe_report_mode_never_blocks_and_existing_plan_unchanged(capsys):
    runner = _load_runner()
    assert runner.main(["--probe-read-surface"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["private_data_reachable"] is True
    assert report["preventive_isolation"] == "not_implemented"

    assert runner.main(["--plan"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["mode"] == "plan"
    assert plan["total_tasks"] == 20
    assert plan["dataset_sha256"] == FROZEN_BASELINE["examples/evaluation/tasks.json"]
