"""Authenticated read-only system, runtime policy, telemetry & G4 evaluation observatory."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from fastapi import APIRouter
from sqlalchemy import func, select

from .eval_integrity import verify_eval_integrity
from .eval_isolation import probe_isolated_read_surface
from .eval_scoring import DATASET_SPLITS, load_regression_dataset
from .models import Conversation, ModelConfig, Provider, Run, ToolOperation, Workspace
from .security import get_host_binding
from .strategy_advisor import build_advisor_report
from .verifiers import ClaimConsistencyVerifier, CodeGateVerifier, ResearchGroundingVerifier, VerifierPipeline

ROOT = Path(__file__).resolve().parents[2]


def _resolve_checkout_root() -> Path:
    if (ROOT / "src" / "omniharness").is_dir():
        return ROOT
    app_root = Path("/app")
    if (app_root / "src" / "omniharness").is_dir():
        return app_root
    return ROOT


def _sanitize_integrity(raw: dict) -> dict:
    """Return integrity baseline report without host-specific root paths."""
    return {
        "baseline_version": raw.get("baseline_version"),
        "checked_at": raw.get("checked_at"),
        "passed": raw.get("passed") is True,
        "frozen_file_count": raw.get("frozen_file_count"),
        "matched_count": raw.get("matched_count"),
        "mismatches": list(raw.get("mismatches") or []),
        "artifacts": [
            {
                "path": item.get("path"),
                "expected_sha256": item.get("expected_sha256"),
                "actual_sha256": item.get("actual_sha256"),
                "match": bool(item.get("match")),
                "present": bool(item.get("present")),
            }
            for item in raw.get("artifacts") or []
        ],
        "note": raw.get("note"),
    }


def _evaluation_metadata(checkout_root: Path | None = None) -> dict:
    base = (checkout_root or _resolve_checkout_root()).resolve()
    try:
        dataset, sha256 = load_regression_dataset(base / "examples" / "evaluation" / "tasks.json")
        tasks = dataset.get("tasks", [])
        categories = {"research": 0, "python": 0, "typescript": 0}
        for task in tasks:
            if task.get("category") == "research":
                categories["research"] += 1
            else:
                lang = str(task.get("language", ""))
                if lang in categories:
                    categories[lang] += 1
        dataset_info = {
            "dataset_id": dataset.get("dataset_id"),
            "dataset_version": dataset.get("dataset_version"),
            "dataset_sha256": sha256,
            "total_tasks": len(tasks),
            "splits": {split: len(ids) for split, ids in DATASET_SPLITS.items()},
            "categories": categories,
        }
    except FileNotFoundError:
        dataset_info = {
            "dataset_id": "omniharness-m0-regression-20",
            "dataset_version": None,
            "dataset_sha256": "",
            "total_tasks": sum(len(ids) for ids in DATASET_SPLITS.values()),
            "splits": {split: len(ids) for split, ids in DATASET_SPLITS.items()},
            "categories": {"research": 10, "python": 5, "typescript": 5},
        }
    return {
        "dataset": dataset_info,
        "integrity": _sanitize_integrity(verify_eval_integrity(root=base)),
        "isolation": {
            "python_mechanism": "pep578_audit_hook_and_env_scrub",
            "typescript_mechanism": "node_permission_model_fs_cwd_only",
            "node_tsc_available": (base / "web" / "node_modules" / "typescript" / "bin" / "tsc").is_file(),
        },
    }


def _collect_telemetry(db) -> dict:
    conversations_total = db.scalar(select(func.count()).select_from(Conversation)) or 0
    runs_rows = list(db.scalars(select(Run)))
    runs_by_status: dict[str, int] = {}
    agent_runs_total = 0
    observed_runs_with_usage = 0
    input_tokens = 0
    output_tokens = 0
    for row in runs_rows:
        runs_by_status[row.status] = runs_by_status.get(row.status, 0) + 1
        snap = row.config_snapshot if isinstance(row.config_snapshot, dict) else {}
        if snap.get("workflow_type") == "agent" or row.mode == "agent":
            agent_runs_total += 1
        usage = row.usage if isinstance(row.usage, dict) else None
        if usage is not None:
            in_tok = usage.get("input_tokens")
            out_tok = usage.get("output_tokens")
            if type(in_tok) is int and in_tok >= 0 and type(out_tok) is int and out_tok >= 0:
                observed_runs_with_usage += 1
                input_tokens += in_tok
                output_tokens += out_tok

    models_total = db.scalar(select(func.count()).select_from(ModelConfig)) or 0
    models_enabled = (
        db.scalar(
            select(func.count())
            .select_from(ModelConfig)
            .join(Provider, ModelConfig.provider_id == Provider.id)
            .where(Provider.enabled.is_(True))
        )
        or 0
    )
    workspaces_total = db.scalar(select(func.count()).select_from(Workspace)) or 0
    workspaces_enabled = (
        db.scalar(select(func.count()).select_from(Workspace).where(Workspace.enabled.is_(True))) or 0
    )
    uncertain_tools = (
        db.scalar(select(func.count()).select_from(ToolOperation).where(ToolOperation.status == "uncertain")) or 0
    )
    return {
        "conversations_total": conversations_total,
        "runs_total": len(runs_rows),
        "runs_by_status": runs_by_status,
        "agent_runs_total": agent_runs_total,
        "models_total": models_total,
        "models_enabled": models_enabled,
        "workspaces_total": workspaces_total,
        "workspaces_enabled": workspaces_enabled,
        "uncertain_tool_operations": uncertain_tools,
        "token_totals": {
            "observed_runs_with_usage": observed_runs_with_usage,
            "input_tokens": input_tokens if observed_runs_with_usage > 0 else None,
            "output_tokens": output_tokens if observed_runs_with_usage > 0 else None,
        },
    }


def create_system_overview_router(factory, settings, engine, get_plugins: Callable[[], list[dict]]) -> APIRouter:
    """Expose authenticated read-only runtime, telemetry, plugin and evaluation state."""
    from . import __version__
    from .api import agent_available

    router = APIRouter(prefix="/api/v1")

    @router.get("/system/overview")
    def system_overview():
        with factory() as db:
            telemetry = _collect_telemetry(db)
        plugins_raw = get_plugins() or []
        plugins = [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "version": item.get("version"),
                "kind": item.get("kind"),
                "status": item.get("status"),
                "side_effect": item.get("side_effect"),
            }
            for item in plugins_raw
            if isinstance(item, dict)
        ]
        binding = get_host_binding(settings)
        verifiers_info = VerifierPipeline(
            [CodeGateVerifier(), ResearchGroundingVerifier(), ClaimConsistencyVerifier()],
            include_plugins=True,
        ).describe()
        return {
            "schema_version": 1,
            "runtime": {
                "version": __version__,
                "stage": "lite-local" if settings.runtime_profile == "lite" else "M4-preview",
                "runtime_profile": settings.runtime_profile,
                "isolation_tier": (
                    "lite_local_process"
                    if settings.runtime_profile == "lite"
                    else ("hardened_container" if settings.enable_tools else "standard_local")
                ),
                "database_dialect": engine.dialect.name,
                "agent_available": agent_available(settings, engine),
                "tools_enabled": bool(settings.enable_tools),
                "auth_mode": binding["auth_mode"],
                "auto_bound": binding["auto_bound"],
                "bound_host": binding["bound_host"],
                "binding_id": binding["binding_id"],
                "review_failure_policy": settings.review_failure_policy,
                "review_revision_policy": settings.review_revision_policy,
                "stage_workflow_version": settings.stage_workflow_version,
                "workspace_workflow_version": settings.workspace_workflow_version,
            },
            "telemetry": telemetry,
            "plugins": plugins,
            "verifiers": verifiers_info,
            "evaluation": _evaluation_metadata(),
        }

    @router.post("/system/eval-isolation-check")
    def eval_isolation_check():
        base = _resolve_checkout_root().resolve()
        probe = probe_isolated_read_surface(root=base, timeout_seconds=15.0)
        integrity = _sanitize_integrity(verify_eval_integrity(root=base))
        return {"isolation_probe": probe, "integrity": integrity}

    @router.get("/system/advisor")
    def system_advisor():
        with factory() as db:
            return build_advisor_report(settings.data_dir, db=db)

    return router
