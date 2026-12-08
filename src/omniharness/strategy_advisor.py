"""G5 Read-Only Strategy Advisor & Same-Budget Controlled Evaluator.

Strict governance boundaries (goal.md G5 & evaluation-protocol.md §五-§六):
- Strictly read-only: NEVER writes DB scheduler state, NEVER mutates
  stage-bindings / default models, and NEVER introduces a second scheduler.
- Holdout Split C firewall: unconditionally drops any record with split=="C" or
  task_id in DATASET_SPLITS["C"] and reports ``excluded_holdout_c_records``.
- Exposes all four required G5 metrics (``avg_tokens_per_succeeded_task``,
  ``total_duration_seconds``, ``repeat_trial_rate``, ``invalid_action_ratio``)
  and evaluates ``baseline``, ``history_memory``, ``fixed_rule``, ``ucb``, and
  ``policy_memory`` under an identical call budget.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from sqlalchemy import select

from .eval_scoring import DATASET_SPLITS, TASK_TO_SPLIT
from .models import ToolOperation

ADVISOR_SCHEMA_VERSION = 1
ADVISOR_ARCHIVE_RELATIVE_PATH = Path("eval-advisor") / "split-ab-attempts.jsonl"

STRATEGY_IDS: tuple[str, ...] = (
    "baseline",
    "history_memory",
    "fixed_rule",
    "ucb",
    "policy_memory",
)

STRATEGY_LABELS: dict[str, str] = {
    "baseline": "Baseline（固定默认基线）",
    "history_memory": "普通历史记忆（History Memory）",
    "fixed_rule": "固定规则（Fixed Rule）",
    "ucb": "在线多臂老虎机（UCB1）",
    "policy_memory": "结构化策略记忆（Policy Memory）",
}

STRUCTURAL_INVALID_CHECK_NAMES: frozenset[str] = frozenset(
    {
        "json_parse",
        "top_level_object",
        "python_syntax",
        "tsc_compile",
        "empty_output",
    }
)

_SPLIT_B_TASK_INDEX: dict[str, int] = {
    task_id: idx for idx, task_id in enumerate(DATASET_SPLITS["B"])
}
_TERMINAL_TOOL_SUCCESS = frozenset({"completed"})


def _safe_nonneg_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _safe_nonneg_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def normalize_task_category(category: Any, task_id: str) -> str:
    raw = str(category or "").strip().lower()
    if raw in {"research", "python", "typescript"}:
        return raw
    if task_id.startswith("python-"):
        return "python"
    if task_id.startswith("typescript-"):
        return "typescript"
    return "research"


def _arm_id(model_name: str, candidate_profile: str) -> str:
    return f"{model_name}::{candidate_profile}"


def sanitize_advisor_attempt(
    record: dict[str, Any],
    *,
    campaign_id: str = "",
    candidate_profile: str | None = None,
) -> dict[str, Any] | None:
    """Project an evaluation record into a leak-free Split A/B advisor entry.

    Returns ``None`` if the record belongs to Holdout Split C or lacks a valid
    ``task_id`` in Split A/B. Never retains ``raw_output``, ``expected``,
    ``verification_evidence``, or host/endpoint paths.
    """
    if not isinstance(record, dict):
        return None
    task_id = str(record.get("task_id") or "").strip()
    mapped_split = TASK_TO_SPLIT.get(task_id)
    raw_split = str(record.get("split") or mapped_split or "").strip().upper()
    if raw_split == "C" or mapped_split == "C":
        return None
    if raw_split not in {"A", "B"}:
        return None

    snap = record.get("model_config_snapshot")
    snap = snap if isinstance(snap, dict) else {}
    model_name = str(
        snap.get("model_name")
        or snap.get("name")
        or record.get("model_name")
        or record.get("condition")
        or "unknown"
    ).strip()
    model_config_id = (
        str(
            snap.get("model_config_id")
            or record.get("model_config_id")
            or record.get("condition")
            or ""
        ).strip()
        or None
    )
    profile = str(
        candidate_profile
        or record.get("candidate_profile")
        or snap.get("candidate_profile")
        or "baseline"
    ).strip()

    in_tok = _safe_nonneg_int(record.get("input_tokens"))
    out_tok = _safe_nonneg_int(record.get("output_tokens"))
    total_tok = _safe_nonneg_int(record.get("total_tokens"))
    if total_tok is None and in_tok is not None and out_tok is not None:
        total_tok = in_tok + out_tok

    repeat_raw = record.get("repeat", 1)
    repeat = repeat_raw if isinstance(repeat_raw, int) and not isinstance(repeat_raw, bool) and repeat_raw >= 1 else 1

    checks = record.get("checks") if isinstance(record.get("checks"), list) else []
    failed_check_names = [
        str(chk.get("name"))
        for chk in checks
        if isinstance(chk, dict) and chk.get("passed") is False and chk.get("name")
    ]

    status = str(record.get("status") or "uncertain").strip().lower()
    terminal_state = str(record.get("terminal_state") or "pending_review").strip().lower()
    passed = record.get("passed") is True
    error_kind = str(record.get("error_kind")).strip() if record.get("error_kind") else None

    return {
        "campaign_id": str(campaign_id or ""),
        "arm_id": _arm_id(model_name, profile),
        "model_config_id": model_config_id,
        "model_name": model_name,
        "candidate_profile": profile,
        "candidate_id": record.get("candidate_id") or record.get("frozen_candidate_id"),
        "task_id": task_id,
        "split": raw_split,
        "category": normalize_task_category(record.get("category"), task_id),
        "repeat": repeat,
        "status": status,
        "terminal_state": terminal_state,
        "passed": passed,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": total_tok,
        "duration_seconds": _safe_nonneg_float(record.get("duration_seconds")),
        "cost_usd": None,
        "error_kind": error_kind,
        "failed_check_names": failed_check_names,
    }


def _is_eval_attempt_invalid(rec: dict[str, Any]) -> bool:
    status = str(rec.get("status") or "").strip().lower()
    if status != "completed":
        return True
    if rec.get("error_kind"):
        return True
    failed = set(rec.get("failed_check_names") or ())
    return bool(failed & STRUCTURAL_INVALID_CHECK_NAMES)


def _wilson_ci95(passed: int, attempts: int) -> dict[str, Any] | None:
    """Deterministic 95% Wilson score confidence interval (ideal for small-N proportions)."""
    if attempts <= 0 or passed < 0 or passed > attempts:
        return None
    z = 1.959963984540054
    p = passed / attempts
    z2 = z * z
    denom = 1.0 + z2 / attempts
    center = (p + z2 / (2.0 * attempts)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * attempts)) / attempts)
    return {
        "low": round(max(0.0, center - half), 4),
        "high": round(min(1.0, center + half), 4),
        "method": "wilson_95",
    }


def _mark_pareto_frontier(arms: list[dict[str, Any]]) -> list[str]:
    """Identify non-dominated arms on (pass_rate maximize, effective_tokens minimize)."""
    frontier_ids: list[str] = []
    for arm in arms:
        pr = arm.get("pass_rate")
        eff = (arm.get("avg_tokens_per_succeeded_task") or {}).get("effective_tokens_per_success")
        if pr is None or eff is None:
            arm["pareto_optimal"] = False
            continue
        dominated = False
        for other in arms:
            if other is arm:
                continue
            opr = other.get("pass_rate")
            oeff = (other.get("avg_tokens_per_succeeded_task") or {}).get("effective_tokens_per_success")
            if opr is None or oeff is None:
                continue
            if opr >= pr and oeff <= eff and (opr > pr or oeff < eff):
                dominated = True
                break
        arm["pareto_optimal"] = not dominated
        if not dominated:
            frontier_ids.append(str(arm["arm_id"]))
    return frontier_ids


def _summarize_slice(records: list[dict[str, Any]]) -> dict[str, Any]:
    attempts = len(records)
    if attempts == 0:
        return {
            "attempts": 0,
            "passed": 0,
            "pass_rate": None,
            "pass_rate_ci95": None,
            "total_tokens": None,
            "observed_token_attempts": 0,
            "avg_tokens_per_succeeded_task": {
                "passed_only_mean_tokens": None,
                "effective_tokens_per_success": None,
            },
            "total_duration_seconds": None,
            "repeat_trial_rate": None,
            "failed_retry_rate": None,
            "invalid_action_ratio": None,
            "invalid_attempt_count": 0,
            "repeat_variance_mean": None,
        }

    passed_records = [r for r in records if r.get("passed") is True]
    passed_count = len(passed_records)
    pass_rate = round(passed_count / attempts, 4)

    token_values = [r["total_tokens"] for r in records if _safe_nonneg_int(r.get("total_tokens")) is not None]
    total_tokens = sum(token_values) if token_values else None

    passed_token_values = [
        r["total_tokens"] for r in passed_records if _safe_nonneg_int(r.get("total_tokens")) is not None
    ]
    passed_only_mean = (
        round(sum(passed_token_values) / len(passed_token_values), 2)
        if passed_token_values and len(passed_token_values) == passed_count
        else (round(sum(passed_token_values) / len(passed_token_values), 2) if passed_token_values else None)
    )
    effective_tokens = (
        round(total_tokens / passed_count, 2)
        if total_tokens is not None and passed_count > 0
        else None
    )

    durations = [r["duration_seconds"] for r in records if _safe_nonneg_float(r.get("duration_seconds")) is not None]
    total_duration = round(sum(durations), 3) if durations else None

    by_arm_task: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in records:
        by_arm_task.setdefault((str(r.get("arm_id")), str(r.get("task_id"))), []).append(r)

    unique_pairs = len(by_arm_task)
    repeat_trial_rate = round((attempts - unique_pairs) / attempts, 4) if attempts > 0 else None

    # Failed retry rate: repeat > 1 attempts where earlier attempt on the same (arm, task) failed.
    failed_retries = 0
    for group in by_arm_task.values():
        ordered = sorted(group, key=lambda x: int(x.get("repeat", 1)))
        saw_failure = False
        for item in ordered:
            if saw_failure and int(item.get("repeat", 1)) > 1:
                failed_retries += 1
            if item.get("passed") is not True:
                saw_failure = True
    failed_retry_rate = round(failed_retries / attempts, 4)

    invalid_count = sum(1 for r in records if _is_eval_attempt_invalid(r))
    invalid_action_ratio = round(invalid_count / attempts, 4)

    # Repeat variance mean across (arm, task) pairs with >=2 repetitions.
    variances: list[float] = []
    for group in by_arm_task.values():
        if len(group) < 2:
            continue
        vals = [1.0 if g.get("passed") is True else 0.0 for g in group]
        mean = sum(vals) / len(vals)
        variances.append(sum((v - mean) ** 2 for v in vals) / len(vals))
    repeat_variance_mean = round(sum(variances) / len(variances), 6) if variances else None

    return {
        "attempts": attempts,
        "passed": passed_count,
        "pass_rate": pass_rate,
        "pass_rate_ci95": _wilson_ci95(passed_count, attempts),
        "total_tokens": total_tokens,
        "observed_token_attempts": len(token_values),
        "avg_tokens_per_succeeded_task": {
            "passed_only_mean_tokens": passed_only_mean,
            "effective_tokens_per_success": effective_tokens,
        },
        "total_duration_seconds": total_duration,
        "repeat_trial_rate": repeat_trial_rate,
        "failed_retry_rate": failed_retry_rate,
        "invalid_action_ratio": invalid_action_ratio,
        "invalid_attempt_count": invalid_count,
        "repeat_variance_mean": repeat_variance_mean,
    }


def _collect_db_tool_operation_summary(db) -> dict[str, Any]:
    rows = list(db.scalars(select(ToolOperation)))
    total = len(rows)
    if total == 0:
        return {
            "total": 0,
            "invalid_or_uncertain": 0,
            "invalid_action_ratio": None,
        }
    invalid_or_uncertain = sum(
        1
        for row in rows
        if (str(row.status or "").lower() not in _TERMINAL_TOOL_SUCCESS) or bool(row.error_code)
    )
    return {
        "total": total,
        "invalid_or_uncertain": invalid_or_uncertain,
        "invalid_action_ratio": round(invalid_or_uncertain / total, 4),
    }


def compute_g5_metrics(
    records: list[dict[str, Any]],
    *,
    tool_ops_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute all G5 evaluation metrics per arm and overall over Split A+B."""
    overall = _summarize_slice(records)

    by_arm: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        by_arm.setdefault(str(rec["arm_id"]), []).append(rec)

    arms_out: list[dict[str, Any]] = []
    for arm_id in sorted(by_arm):
        arm_recs = by_arm[arm_id]
        summary = _summarize_slice(arm_recs)
        splits = {
            split: _summarize_slice([r for r in arm_recs if r.get("split") == split])
            for split in ("A", "B")
            if any(r.get("split") == split for r in arm_recs)
        }
        categories = {
            cat: _summarize_slice([r for r in arm_recs if r.get("category") == cat])
            for cat in ("research", "python", "typescript")
            if any(r.get("category") == cat for r in arm_recs)
        }
        arms_out.append(
            {
                "arm_id": arm_id,
                "model_name": arm_recs[0]["model_name"],
                "model_config_id": arm_recs[0].get("model_config_id"),
                "candidate_profile": arm_recs[0]["candidate_profile"],
                **summary,
                "splits": splits,
                "categories": categories,
            }
        )

    arms_out.sort(
        key=lambda item: (
            -(item["pass_rate"] if item["pass_rate"] is not None else -1.0),
            item["avg_tokens_per_succeeded_task"]["effective_tokens_per_success"]
            if item["avg_tokens_per_succeeded_task"]["effective_tokens_per_success"] is not None
            else float("inf"),
            item["arm_id"],
        )
    )

    pareto_frontier_ids = _mark_pareto_frontier(arms_out)

    return {
        "overall": {
            **overall,
            "workspace_tool_operations": tool_ops_summary
            or {"total": 0, "invalid_or_uncertain": 0, "invalid_action_ratio": None},
        },
        "arms": arms_out,
        "pareto_frontier_arm_ids": pareto_frontier_ids,
    }


def _arm_sort_key_for_selection(arm_summary: dict[str, Any], arm_id: str) -> tuple[float, float, str]:
    pass_rate = arm_summary.get("pass_rate")
    eff_tok = (arm_summary.get("avg_tokens_per_succeeded_task") or {}).get("effective_tokens_per_success")
    return (
        -(float(pass_rate) if pass_rate is not None else -1.0),
        float(eff_tok) if eff_tok is not None else float("inf"),
        arm_id,
    )


def _evaluate_arm_sequence(
    slots: list[tuple[str, int]],
    choices: list[str],
    lookup: dict[tuple[str, str, int], dict[str, Any]],
) -> dict[str, Any]:
    selected_records: list[dict[str, Any]] = []
    missing_slots = 0
    for (task_id, repeat), arm_id in zip(slots, choices, strict=True):
        rec = lookup.get((arm_id, task_id, repeat))
        if rec is None:
            missing_slots += 1
        else:
            selected_records.append(rec)
    summary = _summarize_slice(selected_records)
    arm_counts: dict[str, int] = {}
    for arm_id in choices:
        arm_counts[arm_id] = arm_counts.get(arm_id, 0) + 1
    return {
        "calls_used": len(selected_records),
        "missing_slots": missing_slots,
        "selected_arm_counts": arm_counts,
        **summary,
    }


def run_same_budget_comparison(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare Baseline, History Memory, Fixed Rule, UCB, and Policy Memory under identical budget.

    Only arms covering every observed Split B ``(task_id, repeat)`` slot compete
    in the counterfactual replay so every strategy executes under the exact same
    call budget with zero ungrounded extrapolation.
    """
    split_a = [r for r in records if r.get("split") == "A"]
    split_b = [r for r in records if r.get("split") == "B"]

    slots = sorted(
        {(str(r["task_id"]), int(r.get("repeat", 1))) for r in split_b},
        key=lambda item: (item[1], _SPLIT_B_TASK_INDEX.get(item[0], 999), item[0]),
    )
    if not slots:
        return {
            "budget_calls": 0,
            "same_budget_enforced": True,
            "eligible_arms": [],
            "strategies": [],
            "honest_conclusion": "尚无 Split B 评测样本，无法执行同预算策略对照。",
            "governance_caveat": "B 集样本缺失；不构造离线模拟通过数据。",
        }

    lookup: dict[tuple[str, str, int], dict[str, Any]] = {}
    by_arm_b_slots: dict[str, set[tuple[str, int]]] = {}
    for r in split_b:
        arm_id = str(r["arm_id"])
        key = (str(r["task_id"]), int(r.get("repeat", 1)))
        lookup[(arm_id, key[0], key[1])] = r
        by_arm_b_slots.setdefault(arm_id, set()).add(key)

    slot_set = set(slots)
    eligible_arms = sorted(arm for arm, covered in by_arm_b_slots.items() if slot_set.issubset(covered))
    if not eligible_arms:
        return {
            "budget_calls": len(slots),
            "same_budget_enforced": True,
            "eligible_arms": [],
            "strategies": [],
            "honest_conclusion": "无实验臂完整覆盖当前 Split B 槽位，无法保证严格同预算对比。",
            "governance_caveat": "拒绝在缺损槽位上补齐估算。",
        }

    eligible_a = [r for r in split_a if r["arm_id"] in eligible_arms]
    a_by_arm: dict[str, list[dict[str, Any]]] = {arm: [] for arm in eligible_arms}
    for r in eligible_a:
        a_by_arm[r["arm_id"]].append(r)

    # 1. Baseline: default baseline arm (deepseek-v4.1-flash::baseline -> glm-5.3-flash::baseline -> any baseline)
    baseline_arms = [arm for arm in eligible_arms if arm.endswith("::baseline")]
    if "deepseek-v4.1-flash::baseline" in baseline_arms:
        baseline_arm = "deepseek-v4.1-flash::baseline"
    elif "glm-5.3-flash::baseline" in baseline_arms:
        baseline_arm = "glm-5.3-flash::baseline"
    elif baseline_arms:
        baseline_arm = baseline_arms[0]
    else:
        baseline_arm = eligible_arms[0]
    baseline_choices = [baseline_arm] * len(slots)

    # 2. History Memory: global best arm across Split A regardless of category
    global_a_ranks = sorted(
        eligible_arms,
        key=lambda arm: _arm_sort_key_for_selection(_summarize_slice(a_by_arm[arm]), arm),
    )
    history_arm = global_a_ranks[0]
    history_choices = [history_arm] * len(slots)

    # 3. Fixed Rule: static category heuristic over baseline arms (code vs research), no Split A learning
    fixed_code_arm = (
        "deepseek-v4.1-flash::baseline"
        if "deepseek-v4.1-flash::baseline" in eligible_arms
        else baseline_arm
    )
    fixed_research_arm = (
        "glm-5.3-flash::baseline"
        if "glm-5.3-flash::baseline" in eligible_arms
        else baseline_arm
    )
    fixed_rule_choices: list[str] = []
    for task_id, _repeat in slots:
        cat = normalize_task_category(None, task_id)
        fixed_rule_choices.append(fixed_research_arm if cat == "research" else fixed_code_arm)

    # 4. UCB1: deterministic online bandit within the exact same Split B call budget
    ucb_choices: list[str] = []
    ucb_pulls: dict[str, int] = {arm: 0 for arm in eligible_arms}
    ucb_rewards: dict[str, float] = {arm: 0.0 for arm in eligible_arms}
    ucb_c = 0.5
    for step_idx, (task_id, repeat) in enumerate(slots, start=1):
        unpulled = [arm for arm in eligible_arms if ucb_pulls[arm] == 0]
        if unpulled:
            chosen = unpulled[0]
        else:
            chosen = max(
                eligible_arms,
                key=lambda arm: (
                    (ucb_rewards[arm] / ucb_pulls[arm])
                    + ucb_c * math.sqrt(math.log(step_idx) / ucb_pulls[arm])
                ),
            )
        ucb_choices.append(chosen)
        rec = lookup[(chosen, task_id, repeat)]
        tok = _safe_nonneg_int(rec.get("total_tokens"))
        penalty = min(0.25, (tok or 0) / 100000.0)
        reward = max(0.0, 1.0 - penalty) if rec.get("passed") is True else 0.0
        ucb_pulls[chosen] += 1
        ucb_rewards[chosen] += reward

    # 5. Policy Memory: per-category best verified arm selected strictly on Split A
    category_policy: dict[str, str] = {}
    for cat in ("research", "python", "typescript"):
        cat_candidates = []
        for arm in eligible_arms:
            cat_recs = [r for r in a_by_arm[arm] if r.get("category") == cat]
            if cat_recs:
                cat_candidates.append((arm, _summarize_slice(cat_recs)))
        if cat_candidates:
            best_cat_arm = sorted(
                cat_candidates,
                key=lambda item: _arm_sort_key_for_selection(item[1], item[0]),
            )[0][0]
        else:
            best_cat_arm = history_arm
        category_policy[cat] = best_cat_arm

    policy_choices = [category_policy[normalize_task_category(None, task_id)] for task_id, _ in slots]

    strategy_specs = [
        ("baseline", baseline_choices, f"固定默认执行基线 `{baseline_arm}`。"),
        ("history_memory", history_choices, f"仅依据 A 集全局历史通过率/Token 选取 `{history_arm}`，不区分题型。"),
        ("fixed_rule", fixed_rule_choices, f"静态规则：研究->{fixed_research_arm}，代码->{fixed_code_arm}（未结合 A 集学习）。"),
        ("ucb", ucb_choices, f"在线 UCB1（c={ucb_c}），须在 B 集 {len(slots)} 次同预算内消耗前 {len(eligible_arms)} 次冷启动探索。"),
        ("policy_memory", policy_choices, f"按 A 集分题型策略记忆冻结：{category_policy}。"),
    ]

    strategies_out: list[dict[str, Any]] = []
    baseline_res = _evaluate_arm_sequence(slots, baseline_choices, lookup)
    base_eff_tok = (baseline_res.get("avg_tokens_per_succeeded_task") or {}).get("effective_tokens_per_success")
    base_total_tok = baseline_res.get("total_tokens")

    for strat_id, choices, rationale in strategy_specs:
        res = _evaluate_arm_sequence(slots, choices, lookup)
        eff_tok = (res.get("avg_tokens_per_succeeded_task") or {}).get("effective_tokens_per_success")
        tot_tok = res.get("total_tokens")
        eff_savings_pct = (
            round((base_eff_tok - eff_tok) / base_eff_tok * 100.0, 2)
            if base_eff_tok and base_eff_tok > 0 and eff_tok is not None
            else None
        )
        total_savings_pct = (
            round((base_total_tok - tot_tok) / base_total_tok * 100.0, 2)
            if base_total_tok and base_total_tok > 0 and tot_tok is not None
            else None
        )
        strategies_out.append(
            {
                "strategy_id": strat_id,
                "label": STRATEGY_LABELS[strat_id],
                "rationale": rationale,
                "budget_calls": len(slots),
                **res,
                "effective_token_savings_vs_baseline_pct": eff_savings_pct,
                "total_token_savings_vs_baseline_pct": total_savings_pct,
            }
        )

    best_by_pass_and_eff = sorted(
        strategies_out,
        key=lambda item: (
            -(item["pass_rate"] if item["pass_rate"] is not None else -1.0),
            item["avg_tokens_per_succeeded_task"]["effective_tokens_per_success"]
            if item["avg_tokens_per_succeeded_task"]["effective_tokens_per_success"] is not None
            else float("inf"),
        ),
    )[0]

    honest_conclusion = (
        f"在严格相同的 Split B 预算（{len(slots)} 次调用）下，表现最佳策略为 {best_by_pass_and_eff['label']}："
        f"通过 {best_by_pass_and_eff['passed']}/{best_by_pass_and_eff['calls_used']}"
        f"（{round((best_by_pass_and_eff['pass_rate'] or 0.0) * 100, 1)}%），"
        f"单次成功等效消耗 {best_by_pass_and_eff['avg_tokens_per_succeeded_task']['effective_tokens_per_success']} tokens"
        f"（相较 Baseline 的单次成功等效 Token 变化：{best_by_pass_and_eff['effective_token_savings_vs_baseline_pct']}%）。"
    )

    return {
        "budget_calls": len(slots),
        "same_budget_enforced": True,
        "eligible_arms": eligible_arms,
        "category_policy_from_split_a": category_policy,
        "strategies": strategies_out,
        "honest_conclusion": honest_conclusion,
        "governance_caveat": (
            "Split B 仅含 6 道不同题目（r=2 共 12 次），同预算排序只作候选选型参考，不可直接宣称为因果定论；"
            "真正的泛化能力必须由冻结候选后的单次 Holdout Split C 独立门禁（G6）检验。"
        ),
    }


def load_advisor_archive(archive_path: Path) -> tuple[list[dict[str, Any]], int]:
    """Load Split A/B advisor archive JSONL and defensively filter any Split C rows."""
    if not archive_path.is_file():
        return [], 0
    records: list[dict[str, Any]] = []
    excluded_c = 0
    for line in archive_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        sanitized = sanitize_advisor_attempt(
            raw,
            campaign_id=str(raw.get("campaign_id") or ""),
            candidate_profile=raw.get("candidate_profile"),
        )
        if sanitized is None:
            excluded_c += 1
        else:
            records.append(sanitized)
    return records, excluded_c


def build_advisor_report(
    data_dir: Path,
    db=None,
    *,
    archive_path: Path | None = None,
) -> dict[str, Any]:
    """Build full read-only G5 Strategy Advisor report from local Split A/B archive."""
    resolved_archive = archive_path or (Path(data_dir) / ADVISOR_ARCHIVE_RELATIVE_PATH)
    records, excluded_c = load_advisor_archive(resolved_archive)
    tool_ops_summary = _collect_db_tool_operation_summary(db) if db is not None else None
    metrics = compute_g5_metrics(records, tool_ops_summary=tool_ops_summary)
    comparison = run_same_budget_comparison(records)

    recommendations: list[dict[str, Any]] = []
    cat_policy = comparison.get("category_policy_from_split_a") or {}
    split_b_by_arm = {arm["arm_id"]: arm for arm in metrics["arms"]}
    for category, chosen_arm in cat_policy.items():
        arm_info = split_b_by_arm.get(chosen_arm)
        cat_stats = ((arm_info or {}).get("categories") or {}).get(category) if arm_info else None
        recommendations.append(
            {
                "category": category,
                "recommended_arm": chosen_arm,
                "model_name": (arm_info or {}).get("model_name"),
                "candidate_profile": (arm_info or {}).get("candidate_profile"),
                "observed_pass_rate": (cat_stats or {}).get("pass_rate"),
                "effective_tokens_per_success": ((cat_stats or {}).get("avg_tokens_per_succeeded_task") or {}).get(
                    "effective_tokens_per_success"
                ),
                "approval_required": True,
                "auto_applied": False,
                "note": "只读建议，须由用户在编排或聊天阶段手动确认生效，系统绝不自动写入调度策略。",
            }
        )

    return {
        "schema_version": ADVISOR_SCHEMA_VERSION,
        "archive_present": bool(records),
        "archive_records_total": len(records),
        "governance": {
            "read_only": True,
            "auto_applied": False,
            "mutates_scheduler": False,
            "approval_required": True,
            "holdout_split_c_excluded": True,
            "excluded_holdout_c_records": excluded_c,
        },
        "metrics": metrics,
        "comparison": comparison,
        "recommendations": recommendations,
    }
