"""Proof-carrying, offline-verifiable execution receipts (.omnirun.json).

Produces a sanitized, hash-chained execution receipt for any persisted Run:
- Never exposes API keys, master secrets, host filesystem paths, or private URLs.
- Binds frozen run configuration digest, ordered event chain digest, host-attested
  tool operations & artifact SHA256s, deterministic verifier verdicts, explicit
  uncertain/unknown markers, and provider-reported usage (unknown cost stays null).
- Supports offline tamper verification via ``verify_run_receipt``.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from .models import ArtifactVersion, Run, RunEvent, ToolOperation, now
from .security import get_host_binding
from .verifiers import verify_persisted_run


def _iso_dt(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        return dt.isoformat()
    return str(value)

RECEIPT_SCHEMA = "omniharness.receipt.v1"
_HMAC_DOMAIN = b"omniharness-receipt-hmac-v1:"


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_master_key_bytes(settings) -> bytes | None:
    try:
        key_file = Path(settings.secret_dir) / "master.key"
        if key_file.is_file():
            raw = key_file.read_bytes().strip()
            return raw if raw else None
    except OSError:
        return None
    return None


def compute_receipt_hmac(payload_sha256: str, master_key: bytes) -> str:
    return hmac.new(master_key, _HMAC_DOMAIN + payload_sha256.encode("ascii"), hashlib.sha256).hexdigest()


def _safe_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _sanitize_usage(raw_usage: Any) -> dict[str, Any]:
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    in_tok = _safe_int(usage.get("input_tokens") if usage.get("input_tokens") is not None else usage.get("prompt_tokens"))
    out_tok = _safe_int(usage.get("output_tokens") if usage.get("output_tokens") is not None else usage.get("completion_tokens"))
    tot_tok = _safe_int(usage.get("total_tokens"))
    if tot_tok is None and in_tok is not None and out_tok is not None:
        tot_tok = in_tok + out_tok
    cost = usage.get("cost_usd")
    safe_cost = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0 else None
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": tot_tok,
        "cost_usd": safe_cost,
    }


def _compute_event_chain(events: list[RunEvent]) -> dict[str, Any]:
    running_hash = "0" * 64
    for row in events:
        payload_digest = _sha256_bytes(canonical_json_bytes(row.payload if isinstance(row.payload, dict) else {}))
        link = canonical_json_bytes(
            {
                "prev": running_hash,
                "seq": row.sequence_number,
                "event_type": row.event_type,
                "created_at": _iso_dt(row.created_at),
                "payload_sha256": payload_digest,
            }
        )
        running_hash = _sha256_bytes(link)
    return {
        "count": len(events),
        "first_sequence": events[0].sequence_number if events else None,
        "last_sequence": events[-1].sequence_number if events else None,
        "chain_sha256": running_hash,
    }


async def build_run_receipt(
    db,
    settings,
    run_id: str,
    *,
    include_plugins: bool = True,
) -> dict[str, Any]:
    """Build a sanitized, hash-chained execution receipt for a persisted Run."""
    run = db.get(Run, run_id)
    if run is None:
        raise ValueError("Run not found")

    events = list(
        db.scalars(
            select(RunEvent)
            .where(RunEvent.run_id == run_id)
            .order_by(RunEvent.sequence_number)
        )
    )
    tool_rows = list(
        db.scalars(
            select(ToolOperation)
            .where(ToolOperation.run_id == run_id)
            .order_by(ToolOperation.created_at, ToolOperation.id)
        )
    )
    artifact_rows = list(
        db.scalars(
            select(ArtifactVersion)
            .where(ArtifactVersion.run_id == run_id)
            .order_by(ArtifactVersion.created_at, ArtifactVersion.id)
        )
    )

    artifacts_by_op: dict[str, list[dict[str, Any]]] = {}
    for art in artifact_rows:
        entry = {
            "artifact_id": art.id,
            "kind": art.kind,
            "name": art.name,
            "sha256": art.sha256,
            "size_bytes": art.size_bytes,
        }
        if art.operation_id:
            artifacts_by_op.setdefault(art.operation_id, []).append(entry)

    sanitized_tools: list[dict[str, Any]] = []
    uncertain_ids: list[str] = []
    unknown_items: list[str] = []

    for row in tool_rows:
        params = row.parameters if isinstance(row.parameters, dict) else {}
        res = row.result if isinstance(row.result, dict) else {}
        status = str(row.status or "unknown").lower()
        if status in {"uncertain", "dispatched", "running", "awaiting_approval"}:
            uncertain_ids.append(row.id)
            unknown_items.append(f"tool:{row.tool_name}:{row.id[:12]}:{status}")

        rollback_info = res.get("rollback") if isinstance(res.get("rollback"), dict) else None
        sanitized_tools.append(
            {
                "operation_id": row.id,
                "tool_name": row.tool_name,
                "tool_version": row.tool_version,
                "status": status,
                "error_code": row.error_code,
                "binding_fingerprint": row.binding_fingerprint,
                "path": params.get("path") or res.get("path"),
                "before_sha256": res.get("before_sha256"),
                "after_sha256": res.get("sha256") if row.tool_name == "workspace_patch" else None,
                "exit_code": res.get("exit_code") if type(res.get("exit_code")) is int else None,
                "exit_code_scope": res.get("exit_code_scope"),
                "compound_exit_masking": list(res.get("compound_exit_masking") or []),
                "rollback": (
                    {
                        "action": rollback_info.get("action"),
                        "restored_sha256": rollback_info.get("restored_sha256"),
                        "rolled_back_at": rollback_info.get("rolled_back_at"),
                    }
                    if rollback_info
                    else None
                ),
                "artifacts": artifacts_by_op.get(row.id, []),
            }
        )

    usage = _sanitize_usage(run.usage)
    if usage["cost_usd"] is None:
        unknown_items.append("usage:cost_usd_unknown")

    # Hash only the structural snapshot without leaking raw snapshot contents.
    snap = run.config_snapshot if isinstance(run.config_snapshot, dict) else {}
    config_digest = _sha256_bytes(canonical_json_bytes(snap))

    verification = await verify_persisted_run(db, run_id, include_plugins=include_plugins)

    payload: dict[str, Any] = {
        "receipt_schema": RECEIPT_SCHEMA,
        "generated_at": now().isoformat(),
        "run": {
            "id": run.id,
            "conversation_id": run.conversation_id,
            "status": run.status,
            "mode": run.mode,
            "workflow_version": run.workflow_version,
            "model_label": run.model_label,
            "has_workspace": bool(run.workspace_id),
            "strategy_id": run.strategy_id,
            "verdict": run.verdict,
            "error_code": run.error_code,
            "config_digest_sha256": config_digest,
            "created_at": _iso_dt(run.created_at),
            "started_at": _iso_dt(run.started_at),
            "finished_at": _iso_dt(run.finished_at),
        },
        "event_chain": _compute_event_chain(events),
        "usage": usage,
        "tool_operations": sanitized_tools,
        "artifact_count": len(artifact_rows),
        "host_verification": verification,
        "epistemic_honesty": {
            "host_attested_facts_only": True,
            "uncertain_operation_ids": uncertain_ids,
            "unknown_items": unknown_items,
            "cost_known": usage["cost_usd"] is not None,
        },
    }

    payload_sha256 = _sha256_bytes(canonical_json_bytes(payload))
    binding = get_host_binding(settings)
    master_key = _load_master_key_bytes(settings)
    attestation_hmac = compute_receipt_hmac(payload_sha256, master_key) if master_key else None

    return {
        "receipt_schema": RECEIPT_SCHEMA,
        "payload": payload,
        "integrity": {
            "canonical_encoding": "utf-8-sorted-json-v1",
            "payload_sha256": payload_sha256,
            "binding_id": binding.get("binding_id"),
            "host_attestation_hmac": attestation_hmac,
        },
    }


def verify_run_receipt(
    receipt: dict[str, Any],
    *,
    master_key: bytes | None = None,
) -> dict[str, Any]:
    """Verify an exported ``.omnirun.json`` execution receipt offline."""
    issues: list[str] = []
    if not isinstance(receipt, dict):
        return {
            "valid": False,
            "tampered": True,
            "payload_sha256_match": False,
            "hmac_status": "invalid_structure",
            "issues": ["Receipt root must be a JSON object."],
            "epistemic_summary": {},
        }

    schema = receipt.get("receipt_schema")
    payload = receipt.get("payload")
    integrity = receipt.get("integrity")

    if schema != RECEIPT_SCHEMA:
        issues.append(f"Unsupported receipt_schema: {schema!r}")
    if not isinstance(payload, dict):
        issues.append("Missing or invalid 'payload' object.")
    if not isinstance(integrity, dict):
        issues.append("Missing or invalid 'integrity' object.")

    if issues:
        return {
            "valid": False,
            "tampered": True,
            "payload_sha256_match": False,
            "hmac_status": "invalid_structure",
            "issues": issues,
            "epistemic_summary": {},
        }

    assert isinstance(payload, dict) and isinstance(integrity, dict)
    declared_sha = integrity.get("payload_sha256")
    computed_sha = _sha256_bytes(canonical_json_bytes(payload))
    sha_match = isinstance(declared_sha, str) and hmac.compare_digest(declared_sha, computed_sha)
    if not sha_match:
        issues.append("payload_sha256 mismatch: receipt payload has been modified after export.")

    if payload.get("receipt_schema") != RECEIPT_SCHEMA:
        issues.append("Inner payload receipt_schema mismatch.")

    # Cross-check epistemic honesty consistency against tool_operations.
    tool_ops = payload.get("tool_operations")
    epistemic = payload.get("epistemic_honesty")
    if isinstance(tool_ops, list) and isinstance(epistemic, dict):
        observed_uncertain = sorted(
            str(op.get("operation_id"))
            for op in tool_ops
            if isinstance(op, dict)
            and str(op.get("status") or "").lower() in {"uncertain", "dispatched", "running", "awaiting_approval"}
        )
        declared_uncertain = sorted(str(x) for x in (epistemic.get("uncertain_operation_ids") or []))
        if observed_uncertain != declared_uncertain:
            issues.append("epistemic_honesty.uncertain_operation_ids does not match tool_operations.")
    else:
        issues.append("Missing tool_operations or epistemic_honesty sections.")

    declared_hmac = integrity.get("host_attestation_hmac")
    if master_key is not None:
        if isinstance(declared_hmac, str) and declared_hmac:
            expected_hmac = compute_receipt_hmac(computed_sha, master_key)
            if hmac.compare_digest(declared_hmac, expected_hmac):
                hmac_status = "verified"
            else:
                hmac_status = "mismatch"
                issues.append("host_attestation_hmac mismatch: signature does not match local master key.")
        else:
            hmac_status = "absent"
    else:
        hmac_status = "unverified_no_key" if declared_hmac else "absent"

    host_ver = payload.get("host_verification") if isinstance(payload.get("host_verification"), dict) else {}
    run_info = payload.get("run") if isinstance(payload.get("run"), dict) else {}
    epistemic_summary = {
        "run_id": run_info.get("id"),
        "run_status": run_info.get("status"),
        "host_verification_status": host_ver.get("overall_status"),
        "uncertain_operations_count": len(epistemic.get("uncertain_operation_ids") or [])
        if isinstance(epistemic, dict)
        else None,
        "unknown_items_count": len(epistemic.get("unknown_items") or []) if isinstance(epistemic, dict) else None,
        "cost_known": epistemic.get("cost_known") if isinstance(epistemic, dict) else None,
    }

    return {
        "valid": len(issues) == 0,
        "tampered": not sha_match or hmac_status == "mismatch",
        "payload_sha256_match": sha_match,
        "computed_payload_sha256": computed_sha,
        "hmac_status": hmac_status,
        "issues": issues,
        "epistemic_summary": epistemic_summary,
    }
