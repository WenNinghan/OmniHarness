"""Read-only frozen integrity check for the G4 evaluation artifacts.

evaluation-protocol.md section 1.2 requires the scoring logic and private test
data to live outside the candidate's editable scope; section 6 checklist item 2
asks that they "cannot be modified by the candidate". This module turns that
design constraint into a *reproducible, checkable* artifact: a frozen SHA256
baseline plus a verifier that reports whether every frozen file is byte-identical
to the baseline.

Scope and limits (see
.ai-governance/pre-implementation-m5-integrity-baseline-20261128.md):

* Pure read-only: only ``read_bytes`` + SHA256. No writes, no grading, no model
  calls, no network, no secrets, no writes back into configuration.
* This is a DETECTIVE control, not a PREVENTIVE one. It proves divergence from
  the frozen baseline; it does not stop a process with filesystem write access,
  and it does not sandbox candidate code executed by the graders.
* Report mode never blocks: ``passed`` is carried in the returned dict, and the
  CLI exits 0 regardless. Enforcing a pre-scoring gate is a separate change.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]

BASELINE_VERSION = "2026-11-28.1"

# Byte-level SHA256 of the artifacts that define grading semantics, the private
# dataset and the section-2 evidence contract. Computed on 2026-11-28 before
# any code change; verified again after implementation. Do not edit these files
# without an explicit, recorded re-baseline.
FROZEN_BASELINE: dict[str, str] = {
    "examples/evaluation/tasks.json": "5a373c124d152c54586bdc8a72d12ea2648365840ed75dfbd0655f0389900032",
    "src/omniharness/eval_scoring.py": "ad14bc1f3c77cf7b0f678cf7dd04f06368890aee8b4bf14c7fc6003d266a45e4",
    "src/omniharness/structured_json.py": "37471a1880a51ee0d1231df45ba4c98d81b4c309d76fc35a7dacd8188cc9c434",
    "src/omniharness/eval_evidence.py": "f72bc4e05ec89400f098cab6dd315b5fde8042e551db77be2e7ee96971691fb3",
}

_DETECTIVE_NOTE = (
    "Detective control only: proves byte-identity with the frozen baseline. "
    "It does not prevent a writer with filesystem access, and does not sandbox "
    "candidate code executed by the graders. Enforcing is a separate change."
)


def sha256_file(path: Path) -> str:
    """Return the SHA256 of a file's raw bytes (no normalization)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_eval_integrity(root: Path | None = None) -> dict[str, Any]:
    """Compare every frozen artifact against the baseline, read-only.

    Missing files, non-regular files and targets escaping ``root`` are reported
    conservatively as ``actual=None`` / ``match=False`` -- never guessed as a
    match. No file is created, modified or re-baselined.
    """
    base = (root or ROOT).resolve()
    artifacts: list[dict[str, Any]] = []
    mismatches: list[str] = []

    for rel_path, expected in FROZEN_BASELINE.items():
        target = (base / rel_path).resolve()
        try:
            target.relative_to(base)
            inside_root = True
        except ValueError:
            inside_root = False

        is_regular = inside_root and target.is_file()
        actual: str | None = None
        if is_regular:
            actual = sha256_file(target)
        match = is_regular and actual == expected
        if not match:
            mismatches.append(rel_path)
        artifacts.append(
            {
                "path": rel_path,
                "expected_sha256": expected,
                "actual_sha256": actual,
                "match": bool(match),
                "present": bool(is_regular),
                "inside_root": inside_root,
            }
        )

    return {
        "mode": "verify-integrity",
        "baseline_version": BASELINE_VERSION,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "root": str(base),
        "frozen_file_count": len(FROZEN_BASELINE),
        "matched_count": sum(1 for item in artifacts if item["match"]),
        "passed": not mismatches,
        "mismatches": mismatches,
        "artifacts": artifacts,
        "note": _DETECTIVE_NOTE,
    }
