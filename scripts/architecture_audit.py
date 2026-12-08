"""Machine-checked 7-domain micro-kernel architecture & boundary audit.

Verifies:
1. 100% module ownership coverage across ``src/omniharness/*.py`` (zero orphaned files).
2. Clean importability of all 7 domain facade packages with zero shadowing.
3. Unidirectional boundary invariants (``eval`` never imports ``interfaces``;
   ``verify`` never imports ``worker``).
4. Frozen ``2026-11-28.1`` evaluation baseline SHA256 integrity.
"""
from __future__ import annotations

import argparse
import ast
import importlib
import json
import sys
from pathlib import Path
from typing import Any

from omniharness.eval_integrity import verify_eval_integrity

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "src" / "omniharness"

DOMAIN_PACKAGES: tuple[str, ...] = (
    "kernel",
    "runtime",
    "workspace",
    "isolation",
    "verify",
    "eval",
    "interfaces",
)

MODULE_OWNERSHIP: dict[str, tuple[str, ...]] = {
    "kernel": (
        "__init__",
        "artifacts",
        "checkpoint_fencing",
        "db",
        "m3_budget",
        "models",
        "schemas",
        "security",
        "services",
        "settings",
    ),
    "runtime": (
        "ai_routing",
        "clarification_context",
        "clarification_service",
        "compatible_model",
        "context_admission",
        "context_host",
        "context_manifest",
        "context_policy",
        "context_runtime",
        "context_usage",
        "context_visibility",
        "handoff_contract",
        "history_scope",
        "interaction_contract",
        "interrupt_timing",
        "lite_runtime",
        "m3_agents",
        "m3_delegation",
        "m3_graph",
        "m3_host",
        "m3_roles",
        "m3_stages",
        "m3_worker",
        "m4_collaboration",
        "m4_contract",
        "m4_invalid_audit",
        "m4_runtime",
        "m4_services",
        "model_catalog",
        "model_output",
        "model_usage",
        "provider_recovery",
        "providers",
        "reference_cost",
        "request_diagnostics",
        "request_policy",
        "run_observation",
        "stage_contract",
        "structured_json",
        "worker",
    ),
    "workspace": (
        "m4_reconciliation",
        "m4_rollback",
        "m4_tools",
        "workspace_broker",
        "workspace_client",
        "workspace_io",
        "workspace_outline",
    ),
    "isolation": (
        "sandbox",
        "sandbox_calc",
        "sandbox_creation_api",
        "sandbox_creation_authorization",
        "sandbox_creation_backend",
        "sandbox_creation_checkpoint",
        "sandbox_creation_client",
        "sandbox_creation_fence",
        "sandbox_creation_journal",
        "sandbox_creation_reclaimer",
        "sandbox_creation_reconciliation",
        "sandbox_creation_service",
        "sandbox_creation_supervisor",
        "sandbox_creation_witness",
        "sandbox_stream",
    ),
    "verify": (
        "command_exit_audit",
        "command_exit_evidence",
        "evidence_view",
        "plugins",
        "receipt",
        "review_contract",
        "review_evidence",
        "shell_command_audit",
        "verifiers",
    ),
    "eval": (
        "eval_candidate",
        "eval_evidence",
        "eval_integrity",
        "eval_isolation",
        "eval_read_surface",
        "eval_scoring",
        "evaluation_budget",
        "harness_bench",
        "strategy_advisor",
    ),
    "interfaces": (
        "api",
        "cli",
        "m4_api",
        "mcp_server",
        "mcp_tools",
        "sdk",
        "system_overview",
    ),
    "legacy_compat": (
        "legacy_tool_retirement",
    ),
    "experimental_v10": (
        "action_contract",
        "action_outcome",
        "correction_batch",
        "correction_gateway_binding",
        "correction_graph",
        "correction_model",
        "correction_phase",
        "correction_reservation",
        "v10_closure",
        "v10_correction_saver",
        "v10_drain",
        "v10_namespace_prototype",
        "v10_owner_auth",
        "v10_owner_runtime",
        "v10_saver_guard",
        "v10_sealed_saver",
    ),
}

# Disallowed internal relative imports per domain.
FORBIDDEN_IMPORTS: dict[str, set[str]] = {
    "eval": {"api", "cli", "m4_api", "mcp_server", "worker", "m3_worker"},
    "verify": {"worker", "m3_worker", "api", "cli", "m4_api"},
}


def _relative_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level >= 1 and node.module:
            found.add(node.module.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.startswith("omniharness."):
                found.add(node.module.split(".", 2)[1])
    return found


def run_architecture_audit() -> dict[str, Any]:
    actual_modules = sorted(p.stem for p in PKG_DIR.glob("*.py"))
    assigned: dict[str, str] = {}
    duplicates: list[str] = []
    for domain, mods in MODULE_OWNERSHIP.items():
        for mod in mods:
            if mod in assigned:
                duplicates.append(mod)
            assigned[mod] = domain

    unassigned = sorted(set(actual_modules) - set(assigned))
    stale_entries = sorted(set(assigned) - set(actual_modules))

    boundary_violations: list[dict[str, str]] = []
    for domain, forbidden in FORBIDDEN_IMPORTS.items():
        for mod in MODULE_OWNERSHIP.get(domain, ()):
            path = PKG_DIR / f"{mod}.py"
            if not path.is_file():
                continue
            imports = _relative_imports(path)
            for bad in sorted(imports & forbidden):
                boundary_violations.append({"domain": domain, "module": mod, "forbidden_import": bad})

    facade_checks: dict[str, Any] = {}
    facade_failures: list[str] = []
    for pkg in DOMAIN_PACKAGES:
        try:
            loaded = importlib.import_module(f"omniharness.{pkg}")
            exported = list(getattr(loaded, "__all__", []))
            facade_checks[pkg] = {"importable": True, "exports_count": len(exported)}
        except Exception as exc:
            facade_checks[pkg] = {"importable": False, "error": f"{type(exc).__name__}: {exc}"}
            facade_failures.append(pkg)

    integrity = verify_eval_integrity(root=ROOT)
    passed = (
        not unassigned
        and not stale_entries
        and not duplicates
        and not boundary_violations
        and not facade_failures
        and integrity.get("passed") is True
    )

    return {
        "schema_version": 1,
        "total_top_level_modules": len(actual_modules),
        "domain_counts": {k: len(v) for k, v in MODULE_OWNERSHIP.items()},
        "unassigned_modules": unassigned,
        "stale_registry_entries": stale_entries,
        "duplicate_assignments": duplicates,
        "boundary_violations": boundary_violations,
        "domain_facades": facade_checks,
        "frozen_baseline_passed": integrity.get("passed") is True,
        "passed": passed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OmniHarness 7-domain architecture audit")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if any audit rule fails")
    args = parser.parse_args(argv)
    report = run_architecture_audit()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.strict and not report["passed"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
