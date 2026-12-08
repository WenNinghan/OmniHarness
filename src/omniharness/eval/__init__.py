"""OmniHarness Evaluation Domain: frozen integrity lock, HarnessBench & read-only G5 advisor."""
from ..eval_candidate import CANDIDATE_PROFILES, build_candidate_prompt, candidate_profile_sha256
from ..eval_integrity import BASELINE_VERSION, verify_eval_integrity
from ..eval_isolation import probe_isolated_read_surface
from ..harness_bench import (
    discover_tier2_workspace_tasks,
    run_chaos_epistemic_suite,
    run_harness_bench,
    run_tier2_multifile_selftest,
)
from ..strategy_advisor import build_advisor_report, compute_g5_metrics, run_same_budget_comparison

__all__ = [
    "BASELINE_VERSION",
    "CANDIDATE_PROFILES",
    "build_advisor_report",
    "build_candidate_prompt",
    "candidate_profile_sha256",
    "compute_g5_metrics",
    "discover_tier2_workspace_tasks",
    "probe_isolated_read_surface",
    "run_chaos_epistemic_suite",
    "run_harness_bench",
    "run_same_budget_comparison",
    "run_tier2_multifile_selftest",
    "verify_eval_integrity",
]
