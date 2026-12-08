"""G4 frozen-integrity baseline tests (evaluation-protocol.md section 6, item 2).

Entirely offline and read-only: real files, real SHA256 computation, no model
calls, no loopback API, no secrets, no writes to any frozen artifact. Tampering
is simulated on real temporary *copies*, never on the project's own files.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from omniharness.eval_integrity import (
    BASELINE_VERSION,
    FROZEN_BASELINE,
    sha256_file,
    verify_eval_integrity,
)
from omniharness.eval_scoring import load_regression_dataset

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "m5_evaluate.py"


def _load_runner():
    """Load the CLI script as a module without executing its __main__ block."""
    spec = importlib.util.spec_from_file_location("m5_evaluate_under_test", SCRIPT)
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


def test_baseline_matches_real_files_and_dataset_sha():
    assert BASELINE_VERSION == "2026-11-28.1"
    assert len(FROZEN_BASELINE) == 4
    for rel, expected in FROZEN_BASELINE.items():
        target = ROOT / rel
        assert target.is_file(), rel
        assert sha256_file(target) == expected, rel
    # Cross-check against the long-standing --plan dataset_sha256 in the ledger.
    _, dataset_sha = load_regression_dataset()
    assert dataset_sha == FROZEN_BASELINE["examples/evaluation/tasks.json"]
    assert dataset_sha == "5a373c124d152c54586bdc8a72d12ea2648365840ed75dfbd0655f0389900032"


def test_verify_eval_integrity_default_root_all_match():
    report = verify_eval_integrity()
    assert report["mode"] == "verify-integrity"
    assert report["baseline_version"] == BASELINE_VERSION
    assert report["root"] == str(ROOT.resolve())
    assert report["frozen_file_count"] == 4
    assert report["matched_count"] == 4
    assert report["passed"] is True
    assert report["mismatches"] == []
    assert "Detective" in report["note"]
    assert report["checked_at"].endswith("+00:00")
    assert len(report["artifacts"]) == 4
    for item in report["artifacts"]:
        assert item["path"] in FROZEN_BASELINE
        assert item["expected_sha256"] == FROZEN_BASELINE[item["path"]]
        assert item["actual_sha256"] == item["expected_sha256"]
        assert item["match"] is True
        assert item["present"] is True
        assert item["inside_root"] is True


def test_verify_detects_single_byte_tamper_on_real_temp_copy(tmp_path: Path):
    root = _copy_frozen_tree(tmp_path)
    tampered = "src/omniharness/eval_scoring.py"
    with (root / tampered).open("ab") as stream:
        stream.write(b"\n# tampered\n")

    report = verify_eval_integrity(root=root)
    assert report["passed"] is False
    assert report["mismatches"] == [tampered]
    assert report["matched_count"] == 3
    by_path = {item["path"]: item for item in report["artifacts"]}
    assert by_path[tampered]["match"] is False
    assert by_path[tampered]["actual_sha256"] == sha256_file(root / tampered)
    assert by_path[tampered]["actual_sha256"] != by_path[tampered]["expected_sha256"]
    for rel in FROZEN_BASELINE:
        if rel != tampered:
            assert by_path[rel]["match"] is True


def test_verify_detects_missing_file(tmp_path: Path):
    root = _copy_frozen_tree(tmp_path)
    missing = "src/omniharness/structured_json.py"
    (root / missing).unlink()

    report = verify_eval_integrity(root=root)
    assert report["passed"] is False
    assert report["mismatches"] == [missing]
    by_path = {item["path"]: item for item in report["artifacts"]}
    assert by_path[missing]["present"] is False
    assert by_path[missing]["actual_sha256"] is None
    assert by_path[missing]["match"] is False


def test_verify_refuses_target_outside_root(tmp_path: Path, monkeypatch):
    root = tmp_path / "isolated_root"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"private answer material")
    real_sha = hashlib.sha256(outside.read_bytes()).hexdigest()
    # A real file exists at the escaped target; the guard must still refuse to
    # hash it because resolve() falls outside the designated root.
    monkeypatch.setattr("omniharness.eval_integrity.FROZEN_BASELINE", {"../outside.txt": real_sha})

    report = verify_eval_integrity(root=root)
    assert report["passed"] is False
    assert report["mismatches"] == ["../outside.txt"]
    item = report["artifacts"][0]
    assert item["inside_root"] is False
    assert item["actual_sha256"] is None
    assert item["match"] is False


def test_verify_never_modifies_frozen_files():
    before = {rel: sha256_file(ROOT / rel) for rel in FROZEN_BASELINE}
    verify_eval_integrity()
    verify_eval_integrity()
    after = {rel: sha256_file(ROOT / rel) for rel in FROZEN_BASELINE}
    assert before == after == FROZEN_BASELINE


def test_verify_integrity_cli_reports_full_contract():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--verify-integrity"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    report = json.loads(proc.stdout)
    assert report["mode"] == "verify-integrity"
    assert report["passed"] is True
    assert report["frozen_file_count"] == 4
    assert report["matched_count"] == 4
    assert report["mismatches"] == []
    assert len(report["artifacts"]) == 4
    assert "Detective" in report["note"]


def test_verify_integrity_is_mutually_exclusive_with_other_modes():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--verify-integrity", "--plan"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode != 0
    assert "not allowed with argument" in proc.stderr


def test_report_mode_never_blocks_when_baseline_diverges(tmp_path: Path, monkeypatch, capsys):
    """Control-flow check: a mismatch is reported truthfully but never blocks.

    No function is stubbed -- only the frozen manifest is redirected to a real
    path that does not exist, so the verifier performs a genuine read-only check.
    """
    runner = _load_runner()
    monkeypatch.setattr(
        "omniharness.eval_integrity.FROZEN_BASELINE",
        {"examples/evaluation/absent.json": "0" * 64},
    )
    assert runner.main(["--verify-integrity"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] is False
    assert report["mismatches"] == ["examples/evaluation/absent.json"]
    assert report["artifacts"][0]["actual_sha256"] is None
