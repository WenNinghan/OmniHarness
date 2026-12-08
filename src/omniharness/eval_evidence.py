"""G4 evaluation evidence record contract (evaluation-protocol.md section 2).

This is a *pure record layer*. It never decides pass/fail, never touches grading
logic, and never overwrites an existing attempt record's judgment values. It only
appends auditable fields so every attempt can be checked after the fact.

Design constraints (see .ai-governance/pre-implementation-m5-evidence-record-20261124.md):

* Unknown values stay ``null``: cost, temperature, parameters, parent candidate,
  timing -- nothing is estimated or filled with 0.
* Model config snapshots never contain Keys / credentials.
* Terminal states are conservative: anything not positively known to be a
  completed-and-passed attempt is reported as ``pending_review``.
* Failure reasons are assembled only from observed facts.

Note: ``terminal_state`` is a display-only normalization of the observed
``status`` + ``passed`` values. It is NOT the independent Verifier ``verdict``
from evaluation-protocol.md section 3, and it never writes back to ``passed``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

# evaluation-protocol.md §2: fields every persisted attempt must carry.
# G5-only metrics (repeat-trial rate, invalid-action ratio) are intentionally
# excluded here: they belong to a later stage gate, not the G4 record layer.
EVIDENCE_FIELDS: tuple[str, ...] = (
    "dataset_id",
    "dataset_version",
    "dataset_sha256",
    "task_id",
    "split",
    "candidate_id",
    "parent_candidate_id",
    "model_config_snapshot",
    "started_at",
    "finished_at",
    "recorded_at",
    "duration_seconds",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cost_usd",
    "raw_output",
    "verification_method",
    "verification_evidence",
    "failure_reason",
    "status",
    "terminal_state",
    "passed",
    "repeat",
)

_SENSITIVE_TOKENS = (
    "key",
    "secret",
    "token",
    "password",
    "passwd",
    "credential",
    "authorization",
)

_PENDING_STATUSES = frozenset(
    {
        "uncertain",
        "pending_review",
        "paused",
        "pause_requested",
        "queued",
        "running",
        "awaiting_approval",
        "awaiting_user",
        "awaiting_user_answer",
    }
)
_INTERRUPTED_STATUSES = frozenset({"cancelled", "canceled", "interrupted"})
_SKIPPED_STATUSES = frozenset({"skipped"})
_COMPLETED_STATUSES = frozenset({"completed", "resolved", "pass", "passed"})
_FAILED_STATUSES = frozenset({"failed", "fail", "error"})

TERMINAL_PASSED = "passed"
TERMINAL_FAILED = "failed"
TERMINAL_SKIPPED = "skipped"
TERMINAL_INTERRUPTED = "interrupted"
TERMINAL_PENDING_REVIEW = "pending_review"

_UNKNOWN_SNAPSHOT_NOTE = (
    "temperature and parameters are not observable by the offline runner; "
    "unknown values are kept null and Keys are never included"
)


def sanitize_model_snapshot(raw: Any) -> dict[str, Any]:
    """Return a Key-free copy of a model config snapshot.

    Credential-like keys are dropped by case-insensitive substring matching.
    Non-dict input yields an empty snapshot rather than a fabricated one.
    """
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for name, value in raw.items():
        lowered = str(name).lower().replace("-", "_")
        if any(bad in lowered for bad in _SENSITIVE_TOKENS):
            continue
        cleaned[str(name)] = value
    return cleaned


def terminal_state_for(status: Any, passed: Any) -> str:
    """Conservative terminal state derived only from observed status/result.

    Unknown, empty, or non-terminal statuses resolve to ``pending_review`` --
    they are never guessed to be passed (or even failed).
    """
    s = str(status or "").strip().lower()
    if s in _SKIPPED_STATUSES:
        return TERMINAL_SKIPPED
    if s in _INTERRUPTED_STATUSES:
        return TERMINAL_INTERRUPTED
    if s in _PENDING_STATUSES or s == "":
        return TERMINAL_PENDING_REVIEW
    if s in _COMPLETED_STATUSES:
        return TERMINAL_PASSED if passed is True else TERMINAL_FAILED
    if s in _FAILED_STATUSES:
        return TERMINAL_FAILED
    return TERMINAL_PENDING_REVIEW


def failure_reason_for(
    *,
    status: Any,
    passed: Any,
    checks: Any = None,
    review_status: Any = None,
    error_kind: str | None = None,
    grade_available: bool = True,
) -> str | None:
    """Assemble a failure reason from observed facts only; ``None`` on success."""
    terminal = terminal_state_for(status, passed)
    if terminal == TERMINAL_PASSED:
        return None
    parts: list[str] = [f"terminal_state={terminal}", f"run_status={str(status or 'unknown').strip().lower()}"]
    if review_status:
        parts.append(f"review_status={review_status}")
    if error_kind:
        parts.append(f"error_kind={error_kind}")
    failed_names = [
        str(item.get("name", "unnamed"))
        for item in (checks or [])
        if isinstance(item, dict) and item.get("passed") is False
    ]
    if failed_names:
        parts.append("failed_checks=" + ",".join(failed_names))
    elif not grade_available:
        parts.append("grade_evidence=unavailable")
    elif not checks:
        parts.append("grade_evidence=no_checks")
    return "; ".join(parts)


def total_tokens_for(input_tokens: Any, output_tokens: Any) -> int | None:
    """Sum usage only when both values are real non-negative integers."""
    if (
        isinstance(input_tokens, int)
        and not isinstance(input_tokens, bool)
        and input_tokens >= 0
        and isinstance(output_tokens, int)
        and not isinstance(output_tokens, bool)
        and output_tokens >= 0
    ):
        return input_tokens + output_tokens
    return None


def build_evidence_record(
    base: dict[str, Any],
    *,
    dataset: dict[str, Any],
    dataset_sha256: str,
    task: dict[str, Any] | None = None,
    raw_output: Any = None,
    grade_result: dict[str, Any] | None = None,
    candidate_id: Any = None,
    parent_candidate_id: Any = None,
    model_config_snapshot: Any = None,
    started_at: str | None = None,
    finished_at: str | None = None,
    duration_seconds: float | None = None,
    error_kind: str | None = None,
) -> dict[str, Any]:
    """Append the §2 evidence contract to an existing attempt record.

    ``base`` is copied: its judgment values (``passed``, ``status``, ``checks``,
    ``cost_usd``, ``condition`` ...) are preserved verbatim via ``setdefault``.
    Derived fields are computed from those observed values and never written
    back into them.
    """
    record = dict(base)
    status = record.get("status")
    passed = record.get("passed")
    checks = record.get("checks")
    if checks is None and isinstance(grade_result, dict):
        checks = grade_result.get("checks")

    verification_method: Any = None
    if isinstance(task, dict):
        method = task.get("verification_method")
        if isinstance(method, dict):
            verification_method = method.get("type")
        elif isinstance(method, str):
            verification_method = method

    evidence: dict[str, Any] = {"grader": "deterministic"}
    if isinstance(grade_result, dict):
        evidence.update({k: v for k, v in grade_result.items() if k != "task_id"})
        evidence.setdefault("available", True)
    else:
        evidence["available"] = False
        evidence["note"] = "grading result not attached (non-terminal or offline attempt)"

    snapshot = sanitize_model_snapshot(model_config_snapshot)
    snapshot.setdefault("temperature", None)
    snapshot.setdefault("parameters", None)
    snapshot["key_included"] = False
    snapshot.setdefault("note", _UNKNOWN_SNAPSHOT_NOTE)

    defaults: dict[str, Any] = {
        "dataset_id": dataset.get("dataset_id"),
        "dataset_version": dataset.get("dataset_version"),
        "dataset_sha256": dataset_sha256,
        "candidate_id": candidate_id,
        "parent_candidate_id": parent_candidate_id,
        "model_config_snapshot": snapshot,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration_seconds,
        "total_tokens": total_tokens_for(record.get("input_tokens"), record.get("output_tokens")),
        "raw_output": raw_output,
        "verification_method": verification_method,
        "verification_evidence": evidence,
        "terminal_state": terminal_state_for(status, passed),
        "failure_reason": failure_reason_for(
            status=status,
            passed=passed,
            checks=checks,
            review_status=record.get("review_status"),
            error_kind=error_kind,
            grade_available=isinstance(grade_result, dict),
        ),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    for field, value in defaults.items():
        record.setdefault(field, value)
    # Guarantee the full contract is present; unknown stays null, existing wins.
    for field in EVIDENCE_FIELDS:
        record.setdefault(field, None)
    return record
