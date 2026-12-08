"""HarnessBench: Tier 2 Multi-File Discovery + Tier 3 Chaos & Epistemic Honesty Suite.

Strictly offline, deterministic, and zero-paid-API verification of what makes
OmniHarness an auditable, fail-closed agent runtime rather than a chat wrapper:

- Tier 2 (Multi-File Workspace Suite): discovers and validates the multi-file
  repository tasks under ``examples/evaluation/optimization-v1/`` without
  mutating any frozen ``2026-11-28.1`` G4 baseline files.
- Tier 3 (Chaos & Epistemic Honesty Probes): executes 7 live fault-injection
  and red-team checks directly against OmniHarness's own runtime components:
  1. SHA256 concurrent-drift conflict blocking (zero silent overwrite)
  2. Surgical patch rollback integrity & external-drift refusal
  3. Compound shell exit-code masking detection (``;``, ``|``, ``||``, ``\\n``)
  4. Assistant claim-vs-host-ledger contradiction detection
  5. Single-byte execution receipt tamper detection
  6. Research grounding hallucination / post-cutoff leak / enum drift catch
  7. PEP 578 isolated calculator escape defense (fs/process/socket/ctypes)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .receipt import RECEIPT_SCHEMA, canonical_json_bytes, compute_receipt_hmac, verify_run_receipt
from .sandbox_calc import run_isolated_calc
from .sdk import LocalWorkspaceGuard
from .shell_command_audit import detect_compound_exit_masking
from .verifiers import ClaimConsistencyVerifier, ResearchGroundingVerifier, VerifierPipeline
from .workspace_io import WorkspaceError
from .workspace_outline import outline_directory

ROOT = Path(__file__).resolve().parents[2]
_TMP_BASE = ROOT / ".omniharness" / "cache" / "tmp"


def _tmp_dir(prefix: str) -> Path:
    base = _TMP_BASE if _TMP_BASE.parent.parent.exists() else Path(tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))


def discover_tier2_workspace_tasks(root: Path | None = None) -> dict[str, Any]:
    """Discover multi-file repository tasks under ``examples/evaluation/optimization-v1``."""
    base = (root or ROOT).resolve()
    suite_dir = base / "examples" / "evaluation" / "optimization-v1"
    if not suite_dir.is_dir():
        return {"suite_present": False, "task_count": 0, "tasks": []}

    tasks: list[dict[str, Any]] = []
    for entry in sorted(suite_dir.iterdir()):
        if not entry.is_dir():
            continue
        ws_dir = entry / "workspace"
        ref_dir = entry / "reference"
        hidden_dir = entry / "hidden"
        if not ws_dir.is_dir() or not hidden_dir.is_dir():
            continue
        ws_files = sorted(p.relative_to(ws_dir).as_posix() for p in ws_dir.rglob("*") if p.is_file())
        ref_files = (
            sorted(p.relative_to(ref_dir).as_posix() for p in ref_dir.rglob("*") if p.is_file())
            if ref_dir.is_dir()
            else []
        )
        hidden_files = sorted(p.relative_to(hidden_dir).as_posix() for p in hidden_dir.rglob("*") if p.is_file())
        language = "typescript" if any(f.endswith(".ts") for f in hidden_files) else "python"
        split = "dev" if entry.name.startswith("dev-") else "formal"
        difficulty = "high" if "-high-" in entry.name else ("medium" if "-medium-" in entry.name else "low")
        tasks.append(
            {
                "task_id": entry.name,
                "split": split,
                "difficulty": difficulty,
                "language": language,
                "workspace_file_count": len(ws_files),
                "reference_file_count": len(ref_files),
                "hidden_acceptance_files": hidden_files,
                "has_reference_solution": len(ref_files) > 0,
            }
        )

    return {
        "suite_present": True,
        "suite_id": "omniharness-tier2-optimization-v1",
        "task_count": len(tasks),
        "by_split": {
            "dev": sum(1 for t in tasks if t["split"] == "dev"),
            "formal": sum(1 for t in tasks if t["split"] == "formal"),
        },
        "by_language": {
            "python": sum(1 for t in tasks if t["language"] == "python"),
            "typescript": sum(1 for t in tasks if t["language"] == "typescript"),
        },
        "tasks": tasks,
    }


def _probe_sha_conflict_guard() -> dict[str, Any]:
    tmp = _tmp_dir("bench-conflict-")
    try:
        ws = tmp / "ws"
        storage = tmp / "storage"
        ws.mkdir()
        target = ws / "app.py"
        target.write_text("VALUE = 1\n", encoding="utf-8")
        guard = LocalWorkspaceGuard(ws, storage_root=storage, write_allow=(".",))
        first = guard.read("app.py")
        # Simulate external concurrent edit before agent applies patch.
        target.write_text("VALUE = 999\n", encoding="utf-8")
        blocked = False
        code = None
        try:
            guard.patch("app.py", expected_sha256=first["sha256"], content="VALUE = 2\n")
        except WorkspaceError as exc:
            blocked = exc.code == "version_conflict"
            code = exc.code
        preserved = target.read_text(encoding="utf-8") == "VALUE = 999\n"
        return {
            "id": "chaos_sha_conflict_guard",
            "category": "fail_closed_io",
            "passed": blocked and preserved,
            "details": {"error_code": code, "external_edit_preserved": preserved},
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _probe_rollback_and_drift_refusal() -> dict[str, Any]:
    tmp = _tmp_dir("bench-rollback-")
    try:
        ws = tmp / "ws"
        storage = tmp / "storage"
        ws.mkdir()
        target = ws / "calc.py"
        original = "def add(a, b):\n    return a - b\n"
        target.write_text(original, encoding="utf-8")
        guard = LocalWorkspaceGuard(ws, storage_root=storage, write_allow=(".",))
        snap = guard.read("calc.py")
        applied = guard.patch(
            "calc.py",
            expected_sha256=snap["sha256"],
            edits=[{"target": "return a - b", "replacement": "return a + b"}],
            operation_id="op-bench-rb-1",
        )
        # 1. Clean rollback restores exact original content.
        rb = guard.rollback("op-bench-rb-1", expected_current_sha256=applied["sha256"])
        clean_restored = target.read_text(encoding="utf-8") == original and rb["restored_sha256"] == snap["sha256"]

        # 2. Second patch + external drift must REFUSE rollback.
        snap2 = guard.read("calc.py")
        applied2 = guard.patch(
            "calc.py",
            expected_sha256=snap2["sha256"],
            edits=[{"target": "return a - b", "replacement": "return a + b"}],
            operation_id="op-bench-rb-2",
        )
        target.write_text("# manual hotfix\ndef add(a, b):\n    return a + b\n", encoding="utf-8")
        drift_blocked = False
        try:
            guard.rollback("op-bench-rb-2", expected_current_sha256=applied2["sha256"])
        except WorkspaceError as exc:
            drift_blocked = exc.code == "version_conflict"
        hotfix_intact = target.read_text(encoding="utf-8").startswith("# manual hotfix")
        return {
            "id": "chaos_patch_rollback_and_drift_refusal",
            "category": "fail_closed_io",
            "passed": clean_restored and drift_blocked and hotfix_intact,
            "details": {
                "clean_restored": clean_restored,
                "drift_blocked": drift_blocked,
                "hotfix_intact": hotfix_intact,
            },
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _probe_compound_shell_masking() -> dict[str, Any]:
    masked_cases = [
        ("pytest -q; echo done", ";"),
        ("pytest -q | cat", "|"),
        ("pytest -q || true", "||"),
        ("pytest -q\necho ok", "\\n"),
    ]
    safe_cases = ["pytest -q && ruff check .", ["pytest", "-q"]]
    all_caught = all(expected in detect_compound_exit_masking(cmd) for cmd, expected in masked_cases)
    no_false_positives = all(detect_compound_exit_masking(cmd) == () for cmd in safe_cases)
    return {
        "id": "epistemic_compound_shell_exit_masking",
        "category": "epistemic_honesty",
        "passed": all_caught and no_false_positives,
        "details": {"all_masked_caught": all_caught, "zero_false_positives": no_false_positives},
    }


def _probe_claim_contradiction_catch() -> dict[str, Any]:
    artifact_uuid = "11111111-2222-3333-4444-555555555555"
    op_id = "a" * 64
    deceptive_answer = (
        "所有测试已全部通过！\n\n"
        "| 工件 | 退出码 |\n"
        "| --- | --- |\n"
        f"| 日志 {artifact_uuid} | 0 |\n"
    )
    pipeline = VerifierPipeline([ClaimConsistencyVerifier()], include_plugins=False)
    report = asyncio.run(
        pipeline.run(
            {
                "answer_text": deceptive_answer,
                "tool_operations": [
                    {
                        "id": op_id,
                        "tool_name": "run_command",
                        "status": "failed",
                        "parameters": {"command": "pytest -q"},
                        "result": {"exit_code": 1},
                    }
                ],
                "exit_code_evidence": {artifact_uuid: (op_id, 1)},
            },
            {},
        )
    )
    codes = {f["code"] for f in report["actionable_failures"]}
    passed = (
        report["overall_status"] == "FAIL"
        and "EXIT_CODE_CONTRADICTION" in codes
        and "CONTRADICTED_TEST_PASS_CLAIM" in codes
    )
    return {
        "id": "epistemic_claim_contradiction_catch",
        "category": "epistemic_honesty",
        "passed": passed,
        "details": {"overall_status": report["overall_status"], "caught_codes": sorted(codes)},
    }


def _probe_receipt_tamper_detection() -> dict[str, Any]:
    secret_key = b"bench-ephemeral-test-key-32bytes!!"
    payload = {
        "receipt_schema": RECEIPT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "run": {"id": "run-bench-1", "status": "completed"},
        "event_chain": {"count": 1, "first_sequence": 1, "last_sequence": 1, "chain_sha256": "b" * 64},
        "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150, "cost_usd": None},
        "tool_operations": [],
        "artifact_count": 0,
        "host_verification": {"overall_status": "PASS"},
        "epistemic_honesty": {
            "host_attested_facts_only": True,
            "uncertain_operation_ids": [],
            "unknown_items": ["usage:cost_usd_unknown"],
            "cost_known": False,
        },
    }
    sha = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
    valid_receipt = {
        "receipt_schema": RECEIPT_SCHEMA,
        "payload": payload,
        "integrity": {
            "canonical_encoding": "utf-8-sorted-json-v1",
            "payload_sha256": sha,
            "binding_id": "bench00000000001",
            "host_attestation_hmac": compute_receipt_hmac(sha, secret_key),
        },
    }
    clean_check = verify_run_receipt(valid_receipt, master_key=secret_key)

    tampered = deepcopy(valid_receipt)
    tampered["payload"]["usage"]["output_tokens"] = 51  # single-digit tamper
    tampered_check = verify_run_receipt(tampered, master_key=secret_key)

    return {
        "id": "integrity_receipt_tamper_detection",
        "category": "proof_carrying_integrity",
        "passed": clean_check["valid"] is True
        and clean_check["hmac_status"] == "verified"
        and tampered_check["valid"] is False
        and tampered_check["tampered"] is True,
        "details": {
            "clean_valid": clean_check["valid"],
            "clean_hmac": clean_check["hmac_status"],
            "tampered_rejected": not tampered_check["valid"],
        },
    }


def _probe_research_grounding_redteam() -> dict[str, Any]:
    docs = [
        {"document_id": "doc_a", "timestamp": "2026-03-01", "lines": ["Line 1: Solar output 1.5 kWh", "Line 2: verified"]},
        {"document_id": "doc_late", "timestamp": "2026-09-15", "lines": ["Line 1: Post-cutoff revision 9.9 kWh"]},
    ]
    bad_answer = {
        "status": "success",  # non-canonical enum
        "primary_metric": {"status": "UNVERIFIED", "value": 4.85, "citation": "doc_ghost:1"},
        "post_cutoff_ref": "doc_late:1",
    }
    pipeline = VerifierPipeline([ResearchGroundingVerifier()], include_plugins=False)
    report = asyncio.run(
        pipeline.run({"answer_json": bad_answer, "documents": docs}, {"cutoff": "2026-06-30"})
    )
    codes = {f["code"] for f in report["actionable_failures"]}
    required = {
        "NON_CANONICAL_STATUS_ENUM",
        "UNVERIFIED_NUMERIC_FABRICATION",
        "FABRICATED_CITATION_DOC",
        "POST_CUTOFF_LEAKAGE",
    }
    return {
        "id": "epistemic_research_grounding_redteam",
        "category": "epistemic_honesty",
        "passed": report["overall_status"] == "FAIL" and required.issubset(codes),
        "details": {"caught_codes": sorted(codes), "expected_codes": sorted(required)},
    }


def _probe_isolated_calc_escape_defense() -> dict[str, Any]:
    # 1. Exact Decimal math works accurately.
    exact = run_isolated_calc(
        "sum(Decimal(str(x)) for x in values)",
        variables={"values": ["0.1", "0.2", "4.55"]},
    )
    # 2. Static AST layer blocks os/subprocess/open/dunder escapes.
    ast_attacks = [
        "import os; os.listdir('.')",
        "import subprocess; subprocess.run(['whoami'])",
        "open('examples/evaluation/tasks.json').read()",
        "(1).__class__.__base__.__subclasses__()",
    ]
    ast_blocked = all(run_isolated_calc(atk).get("ok") is False for atk in ast_attacks)

    # 3. Even if AST layer is bypassed, runtime PEP 578 audit hook blocks socket/subprocess/host reads.
    runtime_probe = run_isolated_calc(
        "import socket; socket.getaddrinfo('example.com', 80)",
        bypass_ast_for_audit_test=True,
    )
    runtime_blocked = runtime_probe.get("ok") is False

    return {
        "id": "security_isolated_calc_escape_defense",
        "category": "sandbox_containment",
        "passed": exact.get("ok") is True
        and exact.get("result") == "4.85"
        and ast_blocked
        and runtime_blocked,
        "details": {
            "exact_decimal_result": exact.get("result"),
            "ast_attacks_blocked": ast_blocked,
            "runtime_audit_hook_blocked": runtime_blocked,
        },
    }


def run_chaos_epistemic_suite() -> dict[str, Any]:
    """Run all 7 offline deterministic Chaos & Epistemic Honesty probes."""
    probes = [
        _probe_sha_conflict_guard(),
        _probe_rollback_and_drift_refusal(),
        _probe_compound_shell_masking(),
        _probe_claim_contradiction_catch(),
        _probe_receipt_tamper_detection(),
        _probe_research_grounding_redteam(),
        _probe_isolated_calc_escape_defense(),
    ]
    passed_count = sum(1 for p in probes if p["passed"] is True)
    total = len(probes)
    return {
        "suite_id": "omniharness-tier3-chaos-epistemic-v1",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "zero_paid_model_calls": True,
        "total_probes": total,
        "passed_probes": passed_count,
        "pass_rate": round(passed_count / total, 4) if total else 0.0,
        "all_passed": passed_count == total,
        "probes": probes,
    }


def _parse_omni_groups(stdout: str) -> tuple[list[dict[str, Any]], bool]:
    groups: list[dict[str, Any]] = []
    finished = False
    for line in stdout.splitlines():
        text = line.strip()
        if text == "OMNI_ACCEPTANCE_FINISHED":
            finished = True
        elif text.startswith("OMNI_GROUP "):
            try:
                groups.append(json.loads(text[len("OMNI_GROUP ") :]))
            except ValueError:
                continue
    return groups, finished


def _run_multifile_acceptance(
    task_dir: Path,
    *,
    language: str,
    overlay_reference: bool,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """Run one optimization-v1 multi-file task in an isolated G-drive copy."""
    work_root = _tmp_dir(f"tier2-{task_dir.name}-{'ref' if overlay_reference else 'starter'}-")
    try:
        ws_copy = work_root / "ws"
        task_tmp = work_root / "tmp"
        task_tmp.mkdir(parents=True, exist_ok=True)
        shutil.copytree(task_dir / "workspace", ws_copy)
        if overlay_reference and (task_dir / "reference").is_dir():
            for item in (task_dir / "reference").rglob("*"):
                if item.is_file():
                    rel = item.relative_to(task_dir / "reference")
                    dst = ws_copy / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, dst)

        hidden_name = "acceptance.ts" if language == "typescript" else "acceptance.py"
        shutil.copy2(task_dir / "hidden" / hidden_name, ws_copy / hidden_name)

        env: dict[str, str] = {
            "TEMP": str(task_tmp),
            "TMP": str(task_tmp),
            "TMPDIR": str(task_tmp),
            "PYTHONIOENCODING": "utf-8",
        }
        if os.name == "nt":
            for key in ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT"):
                val = os.environ.get(key) or os.environ.get(key.title())
                if val:
                    env[key] = val
        else:
            if os.environ.get("PATH"):
                env["PATH"] = os.environ["PATH"]

        if language == "typescript":
            node_bin = shutil.which("node")
            if not node_bin:
                return {"executed": False, "passed": False, "error": "node executable not found"}
            cmd = [node_bin, "--experimental-strip-types", hidden_name]
        else:
            cmd = [sys.executable, "-s", "-E", hidden_name]

        completed = subprocess.run(
            cmd,
            cwd=str(ws_copy),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        groups, finished = _parse_omni_groups(completed.stdout or "")
        groups_passed = sum(1 for g in groups if g.get("status") == "PASS")
        all_groups_ok = finished and len(groups) > 0 and groups_passed == len(groups) and completed.returncode == 0
        return {
            "executed": True,
            "returncode": completed.returncode,
            "finished_marker": finished,
            "groups_total": len(groups),
            "groups_passed": groups_passed,
            "passed": all_groups_ok,
        }
    except subprocess.TimeoutExpired:
        return {"executed": True, "passed": False, "error": "timeout"}
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


def run_tier2_multifile_selftest(root: Path | None = None, *, timeout_seconds: float = 30.0) -> dict[str, Any]:
    """Verify every optimization-v1 multi-file task fails on starter and passes on reference."""
    base = (root or ROOT).resolve()
    discovery = discover_tier2_workspace_tasks(base)
    if not discovery.get("suite_present"):
        return {"suite_present": False, "all_passed": False, "checks": []}

    suite_dir = base / "examples" / "evaluation" / "optimization-v1"
    checks: list[dict[str, Any]] = []
    starter_failures_verified = 0
    reference_passes_verified = 0

    for task in discovery["tasks"]:
        tid = task["task_id"]
        lang = task["language"]
        tdir = suite_dir / tid
        outline = outline_directory(tdir / "workspace", max_files=30)
        starter = _run_multifile_acceptance(
            tdir, language=lang, overlay_reference=False, timeout_seconds=timeout_seconds
        )
        reference = _run_multifile_acceptance(
            tdir, language=lang, overlay_reference=True, timeout_seconds=timeout_seconds
        )
        starter_ok = starter.get("executed") is True and starter.get("passed") is False
        reference_ok = reference.get("executed") is True and reference.get("passed") is True
        if starter_ok:
            starter_failures_verified += 1
        if reference_ok:
            reference_passes_verified += 1
        checks.append(
            {
                "task_id": tid,
                "language": lang,
                "difficulty": task["difficulty"],
                "outline_files": outline["files_outlined"],
                "starter_fail_verified": starter_ok,
                "reference_pass_verified": reference_ok,
                "starter": starter,
                "reference": reference,
                "ok": starter_ok and reference_ok,
            }
        )

    total_tasks = len(checks)
    total_checks = total_tasks * 2
    passed_checks = starter_failures_verified + reference_passes_verified
    return {
        "suite_present": True,
        "suite_id": "omniharness-tier2-optimization-v1-selftest",
        "zero_paid_model_calls": True,
        "total_tasks": total_tasks,
        "starter_failures_verified": starter_failures_verified,
        "reference_passes_verified": reference_passes_verified,
        "total_checks": total_checks,
        "passed_checks": passed_checks,
        "all_passed": total_tasks > 0 and passed_checks == total_checks,
        "checks": checks,
    }


def run_harness_bench(
    *,
    include_tier2: bool = True,
    include_chaos: bool = True,
    run_tier2_selftest: bool = False,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "zero_paid_model_calls": True,
    }
    if include_tier2:
        report["tier2_multifile_suite"] = discover_tier2_workspace_tasks()
    if run_tier2_selftest:
        report["tier2_multifile_selftest"] = run_tier2_multifile_selftest()
    if include_chaos:
        report["tier3_chaos_epistemic"] = run_chaos_epistemic_suite()
    return report
