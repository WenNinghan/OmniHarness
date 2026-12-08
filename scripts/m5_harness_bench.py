"""CLI runner for HarnessBench (Tier 2 multi-file discovery + Tier 3 chaos & epistemic suite)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from omniharness.harness_bench import run_harness_bench


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OmniHarness HarnessBench offline suite runner")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--chaos-only", action="store_true", help="Run only Tier 3 chaos & epistemic honesty probes")
    mode.add_argument("--tier2-discover", action="store_true", help="Discover Tier 2 multi-file workspace tasks only")
    mode.add_argument("--all", action="store_true", help="Run Tier 2 discovery and Tier 3 chaos suite (default)")
    parser.add_argument(
        "--tier2-selftest",
        action="store_true",
        help="Execute isolated starter-fail & reference-pass acceptance on all Tier 2 multi-file tasks",
    )
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON output file path")
    args = parser.parse_args(argv)

    include_tier2 = not args.chaos_only
    include_chaos = not args.tier2_discover
    report = run_harness_bench(
        include_tier2=include_tier2,
        include_chaos=include_chaos,
        run_tier2_selftest=bool(args.tier2_selftest),
    )

    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)

    if include_chaos and not report["tier3_chaos_epistemic"]["all_passed"]:
        return 2
    if args.tier2_selftest and not report.get("tier2_multifile_selftest", {}).get("all_passed", False):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
