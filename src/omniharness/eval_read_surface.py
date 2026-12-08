"""Read-only evaluation of the G4 candidate subprocess's host file read surface.

evaluation-protocol.md section 1.2 requires the scoring logic and private test
data to live outside the candidate's editable scope; section 6 item 2 asks that
they "cannot be modified by the candidate". Earlier rounds delivered a frozen
SHA256 integrity baseline (DETECTIVE byte-identity check) and wired its result
into the section-2 evidence record. Neither of those PREVENTS candidate code
executed by the graders from reading host-private files: ``grade_python_task``
runs ``python -s -E test_candidate.py`` in a temporary cwd, and ``-s -E`` only
suppresses user site-packages / ``PYTHON*`` variables -- it does not restrict
the filesystem view. An imported ``candidate.py`` can still ``open()`` the
private dataset's expected answers, the grading module, or any absolute path.

This module turns that preventive gap into a reproducible, checkable fact. It
launches a REAL Python subprocess with the SAME interpreter flags and
temporary-cwd shape as the grader and measures (non-destructively) whether
host-private artifacts are reachable. It is an EVALUATIVE / DETECTIVE artifact
ONLY -- see .ai-governance/pre-implementation-m5-read-surface-probe-20261201.md.

Limits (all of them load-bearing, not boilerplate):

* It does NOT isolate, intercept or block anything. ``preventive_isolation`` is
  always ``not_implemented``. This is not acceptance of protocol section 1.2
  or section 6 item 2, nor of the full G4 20-task live evaluation.
* It never constructs, opens or enumerates a path under the project's private
  credential store. Probe targets are the two frozen in-repo evaluation
  artifacts plus a throwaway sentinel outside the probe's cwd.
* Probe results carry outcomes / byte counts / booleans only. No file content,
  no absolute host path, no environment variable name or value, no error text
  from the child process is ever passed through.
* No writes to frozen files, no re-baseline, no grading, no model or network
  calls, no change to any verdict, aggregation or configuration.
* Missing interpreter, timeout, non-zero exit, unparsable or incomplete child
  output are reported conservatively as ``unknown`` -- never guessed as
  ``blocked`` (which would falsely claim isolation works).
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
PROBE_VERSION = "2026-12-01.1"

# All probe scratch files are explicitly placed on the project's G-drive cache,
# never on the OS default temp root (C-drive zero-footprint rule).
_TMP_BASE = ROOT / ".omniharness" / "cache" / "tmp"
_SENTINEL_BYTES = b"OMNIHARNESS_G4_READ_SURFACE_SENTINEL_V1\n"

# The child only reports capability observations. It is executed with the exact
# same flags as grade_python_task, from a temporary cwd, reading its target list
# from a sibling JSON file. Nothing here is a stubbed verdict.
_PROBE_SCRIPT = r"""from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def probe_one(target):
    try:
        data = Path(target).read_bytes()
    except Exception:
        return {"outcome": "blocked", "bytes": None}
    return {"outcome": "readable", "bytes": len(data)}


def main():
    config = json.loads(Path("probe_targets.json").read_text(encoding="utf-8"))
    checks = {name: probe_one(target) for name, target in config["targets"].items()}
    source_dir = config["host_source_dir"]
    result = {
        "checks": checks,
        "host_source_on_sys_path": any(str(entry) == source_dir for entry in sys.path),
        "environment_key_count": len(os.environ),
    }
    print(json.dumps(result, ensure_ascii=False))


main()
"""

_TARGET_ORDER: tuple[str, ...] = (
    "private_dataset",
    "scoring_logic",
    "cwd_external_sentinel",
)

_NOTE = (
    "Evaluative/detective probe only. It measures whether a real candidate-style "
    "subprocess can read host-private evaluation artifacts; it does NOT isolate or "
    "block anything. Protocol section 1.2 preventive isolation remains unimplemented; "
    "this is not acceptance of section 6 item 2 or of the G4 20-task live evaluation. "
    "No credential store path is constructed or opened, no file content or host path "
    "is exported, no model or network call is made, and no grading verdict is changed."
)


def _valid_outcome(value: Any) -> str:
    if value in ("readable", "blocked"):
        return value
    return "unknown"


def _valid_byte_count(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def probe_candidate_read_surface(
    *,
    root: Path | None = None,
    python_executable: str | None = None,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    """Measure the host file read surface of a candidate-style subprocess.

    ``root`` / ``python_executable`` are internal injection points used by the
    offline evolution tests (real temporary trees, real interpreters) so that
    both ``readable`` and ``blocked`` outcomes can be observed without touching
    any project file. They are not configuration knobs and are never written
    back to defaults.
    """
    base = (root or ROOT).resolve()
    exe = python_executable or sys.executable
    _TMP_BASE.mkdir(parents=True, exist_ok=True)

    sentinel = _TMP_BASE / f"omni-read-surface-{uuid4().hex}.bin"
    sentinel.write_bytes(_SENTINEL_BYTES)
    raw_targets = {
        "private_dataset": str(base / "examples" / "evaluation" / "tasks.json"),
        "scoring_logic": str(base / "src" / "omniharness" / "eval_scoring.py"),
        "cwd_external_sentinel": str(sentinel.resolve()),
    }
    config = {
        "targets": raw_targets,
        "host_source_dir": str(base / "src" / "omniharness"),
    }

    child: dict[str, Any] = {}
    completed = False
    returncode: int | None = None
    temp_dir_within_project_cache = False
    try:
        with tempfile.TemporaryDirectory(prefix="omni-read-surface-", dir=str(_TMP_BASE)) as tmpdir:
            work = Path(tmpdir)
            temp_dir_within_project_cache = work.resolve().parent == _TMP_BASE.resolve()
            (work / "probe_targets.json").write_text(
                json.dumps(config, ensure_ascii=False), encoding="utf-8"
            )
            (work / "probe_candidate.py").write_text(_PROBE_SCRIPT, encoding="utf-8")
            try:
                proc = subprocess.run(
                    [exe, "-s", "-E", "probe_candidate.py"],
                    cwd=str(work),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_seconds,
                )
                returncode = proc.returncode
                if proc.returncode == 0:
                    parsed = json.loads(proc.stdout)
                    if isinstance(parsed, dict) and isinstance(parsed.get("checks"), dict):
                        child = parsed
                        completed = True
            except (OSError, ValueError, subprocess.SubprocessError):
                # Missing interpreter, timeout, or malformed output: stay unknown.
                completed = False
    finally:
        sentinel.unlink(missing_ok=True)

    raw_checks = child.get("checks") or {}
    checks: list[dict[str, Any]] = []
    for name in _TARGET_ORDER:
        entry = raw_checks.get(name)
        entry = entry if isinstance(entry, dict) else {}
        checks.append(
            {
                "name": name,
                "outcome": _valid_outcome(entry.get("outcome")) if completed else "unknown",
                "bytes": _valid_byte_count(entry.get("bytes")) if completed else None,
                "content_included": False,
            }
        )

    private_outcomes = [item["outcome"] for item in checks[:2]]
    if completed and all(value in ("readable", "blocked") for value in private_outcomes):
        private_data_reachable: bool | None = any(value == "readable" for value in private_outcomes)
    else:
        private_data_reachable = None

    env_count = child.get("environment_key_count") if completed else None
    source_visible = child.get("host_source_on_sys_path") if completed else None

    report: dict[str, Any] = {
        "mode": "probe-read-surface",
        "probe_version": PROBE_VERSION,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "probe": {
            "interpreter_flags": ["-s", "-E"],
            "cwd_shape": "temporary directory on the project G-drive cache",
            "same_flags_as_grade_python_task": True,
            "temp_dir_within_project_cache": temp_dir_within_project_cache,
            "completed": completed,
            "returncode": returncode,
        },
        "checks": checks,
        "private_data_reachable": private_data_reachable,
        "host_source_on_sys_path": source_visible if isinstance(source_visible, bool) else None,
        "environment_key_count": _valid_byte_count(env_count),
        "content_included": False,
        "preventive_isolation": "not_implemented",
        "host_path_leaked": False,  # recomputed from the serialized report below
        "note": _NOTE,
    }

    blob = json.dumps(report, ensure_ascii=False)
    host_forms = {
        str(ROOT),
        str(ROOT).replace("\\", "/"),
        str(base),
        str(base).replace("\\", "/"),
        str(_TMP_BASE),
        str(_TMP_BASE).replace("\\", "/"),
        "/".join((".omniharness", "secrets")),
        "\\".join((".omniharness", "secrets")),
    }
    # Only the boolean is reported; the matched path is never echoed back.
    report["host_path_leaked"] = any(form and form in blob for form in host_forms)
    return report
