"""CLI to aggregate Split A/B evidence and run G5 same-budget 5-strategy comparison."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from omniharness.eval_integrity import verify_eval_integrity  # noqa: E402
from omniharness.eval_scoring import TASK_TO_SPLIT  # noqa: E402
from omniharness.strategy_advisor import (  # noqa: E402
    ADVISOR_ARCHIVE_RELATIVE_PATH,
    build_advisor_report,
    sanitize_advisor_attempt,
)


def _infer_candidate_profile(run_dir: Path, raw_record: dict[str, Any], summary_meta: dict[str, Any]) -> str:
    snap = raw_record.get("model_config_snapshot")
    if isinstance(snap, dict) and snap.get("candidate_profile"):
        return str(snap["candidate_profile"])
    if raw_record.get("candidate_profile"):
        return str(raw_record["candidate_profile"])
    if summary_meta.get("candidate_profile"):
        return str(summary_meta["candidate_profile"])
    fcid = str(raw_record.get("frozen_candidate_id") or summary_meta.get("frozen_candidate_id") or "")
    if "rc1" in fcid.lower() or "rc1" in run_dir.name.lower():
        return "omniharness-rc1"
    return "baseline"


def collect_sanitized_split_ab(scan_dirs: list[Path]) -> tuple[list[dict[str, Any]], int, list[str]]:
    """Collect sanitized Split A/B attempts across evaluation directories, dropping any Split C rows."""
    sanitized: list[dict[str, Any]] = []
    excluded_c = 0
    seen_dedupe: set[tuple[str, str, int]] = set()
    campaigns: list[str] = []

    for base_dir in scan_dirs:
        if not base_dir.exists():
            continue
        for results_path in sorted(base_dir.rglob("results.jsonl")):
            run_dir = results_path.parent
            campaigns.append(run_dir.name)
            summary_meta: dict[str, Any] = {}
            summary_path = run_dir / "summary.json"
            if summary_path.is_file():
                try:
                    loaded = json.loads(summary_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        summary_meta = loaded
                except json.JSONDecodeError:
                    summary_meta = {}

            for line in results_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                raw = json.loads(line)
                task_id = str(raw.get("task_id") or "")
                raw_split = str(raw.get("split") or TASK_TO_SPLIT.get(task_id) or "").upper()
                if raw_split == "C" or TASK_TO_SPLIT.get(task_id) == "C":
                    excluded_c += 1
                    continue
                profile = _infer_candidate_profile(run_dir, raw, summary_meta)
                item = sanitize_advisor_attempt(
                    raw,
                    campaign_id=run_dir.name,
                    candidate_profile=profile,
                )
                if item is None:
                    excluded_c += 1
                    continue
                dedupe_key = (str(item["arm_id"]), str(item["task_id"]), int(item["repeat"]))
                if dedupe_key in seen_dedupe:
                    continue
                seen_dedupe.add(dedupe_key)
                sanitized.append(item)

    return sanitized, excluded_c, sorted(set(campaigns))


def write_advisor_archive(archive_path: Path, records: list[dict[str, Any]]) -> None:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(item, ensure_ascii=False, allow_nan=False) for item in records]
    archive_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build leak-free Split A/B archive & run G5 strategy comparison")
    parser.add_argument("--scan-dir", type=Path, action="append", required=True, help="Directory with evaluation runs")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=ROOT / ".omniharness" / "data",
        help="Runtime data_dir holding eval-advisor archive",
    )
    parser.add_argument(
        "--write-advisor-archive",
        type=Path,
        default=None,
        help="Explicit JSONL output path (defaults to <data-dir>/eval-advisor/split-ab-attempts.jsonl)",
    )
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON report path")
    parser.add_argument("--require-integrity", action="store_true", help="Fail if frozen baseline integrity fails")

    args = parser.parse_args(argv)
    integrity = verify_eval_integrity()
    if args.require_integrity and not integrity.get("passed"):
        raise RuntimeError("Frozen evaluation integrity check failed (--require-integrity)")

    archive_path = args.write_advisor_archive or (args.data_dir / ADVISOR_ARCHIVE_RELATIVE_PATH)
    records, excluded_c, campaigns = collect_sanitized_split_ab(args.scan_dir)
    write_advisor_archive(archive_path, records)
    report = build_advisor_report(args.data_dir, archive_path=archive_path)

    report["governance"]["excluded_holdout_c_records"] = report["governance"]["excluded_holdout_c_records"] + excluded_c
    report["campaigns_scanned"] = campaigns
    report["integrity"] = {
        "baseline_version": integrity.get("baseline_version"),
        "passed": integrity.get("passed") is True,
        "matched_count": integrity.get("matched_count"),
        "frozen_file_count": integrity.get("frozen_file_count"),
    }

    encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
