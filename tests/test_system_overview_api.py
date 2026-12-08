"""Tests for authenticated read-only /api/v1/system/overview & eval-isolation-check."""
from __future__ import annotations

import json
from pathlib import Path

from conftest import create_chat


def test_system_overview_requires_auth_and_post_requires_header(environment):
    settings, _, _, client = environment

    no_header = client.post("/api/v1/system/eval-isolation-check", json={})
    # conftest sets X-Omni-Request globally; test explicit removal cleanly.
    saved = client.headers.pop("X-Omni-Request")
    try:
        res_no_hdr = client.post("/api/v1/system/eval-isolation-check", json={})
        assert res_no_hdr.status_code == 403
        assert res_no_hdr.json()["detail"]["code"] == "REQUEST_HEADER_REQUIRED"
    finally:
        client.headers["X-Omni-Request"] = saved
    assert no_header.status_code == 200

    assert client.get("/api/v1/system/overview").status_code == 200
    settings.auth_mode = "pairing"
    client.cookies.clear()
    assert client.get("/api/v1/system/overview").status_code == 401
    assert client.get("/api/v1/system/advisor").status_code == 401
    assert client.post("/api/v1/system/eval-isolation-check", json={}).status_code == 401


def test_system_overview_reports_telemetry_integrity_and_zero_leaks(environment):
    _, _, _, client = environment
    create_chat(client, adapter="mock")

    resp = client.get("/api/v1/system/overview")
    assert resp.status_code == 200, resp.text
    payload = resp.json()

    assert payload["schema_version"] == 1
    assert payload["runtime"]["database_dialect"] == "sqlite"
    assert payload["runtime"]["agent_available"] is False
    assert payload["runtime"]["auth_mode"] == "local_auto"
    assert payload["runtime"]["auto_bound"] is True
    assert payload["runtime"]["bound_host"]
    assert len(payload["runtime"]["binding_id"]) == 16
    assert payload["runtime"]["review_revision_policy"] in {"off", "bounded"}

    telemetry = payload["telemetry"]
    assert telemetry["conversations_total"] >= 1
    assert telemetry["runs_total"] >= 1
    assert telemetry["models_enabled"] >= 1
    assert telemetry["token_totals"]["input_tokens"] is None

    dataset = payload["evaluation"]["dataset"]
    assert dataset["total_tasks"] == 20
    assert dataset["splits"] == {"A": 8, "B": 6, "C": 6}
    assert dataset["categories"] == {"research": 10, "python": 5, "typescript": 5}

    integrity = payload["evaluation"]["integrity"]
    assert integrity["passed"] is True
    assert integrity["frozen_file_count"] == 4
    assert integrity["matched_count"] == 4
    assert "root" not in integrity

    iso_resp = client.post("/api/v1/system/eval-isolation-check", json={})
    assert iso_resp.status_code == 200, iso_resp.text
    iso = iso_resp.json()
    assert iso["isolation_probe"]["private_data_reachable"] is False
    assert iso["isolation_probe"]["preventive_isolation"] == "runtime_enforced"
    assert [c["outcome"] for c in iso["isolation_probe"]["checks"]] == ["blocked", "blocked", "blocked"]
    assert iso["integrity"]["passed"] is True

    # Ensure no host paths or secret expected dataset answers leak into either payload.
    blob = json.dumps([payload, iso], ensure_ascii=False)
    repo_root = Path(__file__).resolve().parents[1]
    for forbidden in (
        str(repo_root),
        str(repo_root).replace("\\", "/"),
        ":\\".join(("C", "Users")),
        "/".join((".omniharness", "secrets")),
        "4.85",
        "DISPUTED",
    ):
        assert forbidden not in blob


def test_system_overview_evaluation_metadata_handles_packaged_runtime_without_dataset(tmp_path):
    from shutil import copy2

    from omniharness.system_overview import ROOT, _evaluation_metadata

    pkg = tmp_path / "src" / "omniharness"
    pkg.mkdir(parents=True)
    for name in ("eval_scoring.py", "structured_json.py", "eval_evidence.py"):
        copy2(ROOT / "src" / "omniharness" / name, pkg / name)

    meta = _evaluation_metadata(checkout_root=tmp_path)
    assert meta["dataset"]["dataset_id"] == "omniharness-m0-regression-20"
    assert meta["dataset"]["dataset_sha256"] == ""
    assert meta["dataset"]["total_tasks"] == 20
    assert meta["dataset"]["splits"] == {"A": 8, "B": 6, "C": 6}
    assert meta["integrity"]["matched_count"] == 3
    assert meta["integrity"]["mismatches"] == ["examples/evaluation/tasks.json"]
    assert meta["integrity"]["passed"] is False


def test_system_advisor_endpoint_reads_archive_excludes_split_c_and_never_auto_applies(environment):
    settings, _, _, client = environment

    # Empty archive state
    empty_resp = client.get("/api/v1/system/advisor")
    assert empty_resp.status_code == 200, empty_resp.text
    empty_data = empty_resp.json()
    assert empty_data["archive_present"] is False
    assert empty_data["governance"]["read_only"] is True
    assert empty_data["governance"]["auto_applied"] is False
    assert empty_data["governance"]["mutates_scheduler"] is False

    # Write Split A/B archive plus one poisoned Split C entry to verify defensive filtering.
    from omniharness.eval_scoring import DATASET_SPLITS
    from omniharness.strategy_advisor import ADVISOR_ARCHIVE_RELATIVE_PATH

    archive_file = settings.data_dir / ADVISOR_ARCHIVE_RELATIVE_PATH
    archive_file.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for tid in DATASET_SPLITS["A"]:
        rows.append(
            {
                "task_id": tid,
                "split": "A",
                "category": "research" if tid.startswith("research") else ("python" if tid.startswith("python") else "typescript"),
                "repeat": 1,
                "status": "completed",
                "terminal_state": "passed",
                "passed": True,
                "input_tokens": 100,
                "output_tokens": 50,
                "duration_seconds": 1.0,
                "model_config_snapshot": {"model_name": "glm-5.3-flash", "candidate_profile": "omniharness-rc1"},
            }
        )
    for rep in (1, 2):
        for tid in DATASET_SPLITS["B"]:
            rows.append(
                {
                    "task_id": tid,
                    "split": "B",
                    "category": "research" if tid.startswith("research") else ("python" if tid.startswith("python") else "typescript"),
                    "repeat": rep,
                    "status": "completed",
                    "terminal_state": "passed",
                    "passed": True,
                    "input_tokens": 120,
                    "output_tokens": 80,
                    "duration_seconds": 1.2,
                    "model_config_snapshot": {"model_name": "glm-5.3-flash", "candidate_profile": "omniharness-rc1"},
                }
            )
    rows.append(
        {
            "task_id": DATASET_SPLITS["C"][0],
            "split": "C",
            "repeat": 1,
            "status": "completed",
            "passed": True,
            "input_tokens": 999,
            "output_tokens": 999,
        }
    )
    archive_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    resp = client.get("/api/v1/system/advisor")
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["archive_present"] is True
    assert payload["archive_records_total"] == len(DATASET_SPLITS["A"]) + 2 * len(DATASET_SPLITS["B"])
    assert payload["governance"]["excluded_holdout_c_records"] == 1
    assert payload["governance"]["auto_applied"] is False
    assert payload["comparison"]["budget_calls"] == 12
    assert payload["comparison"]["same_budget_enforced"] is True
    assert len(payload["comparison"]["strategies"]) == 5

    blob = json.dumps(payload, ensure_ascii=False)
    repo_root = Path(__file__).resolve().parents[1]
    for forbidden in (
        str(repo_root),
        str(repo_root).replace("\\", "/"),
        ":\\".join(("C", "Users")),
        "/".join((".omniharness", "secrets")),
        DATASET_SPLITS["C"][0],
    ):
        assert forbidden not in blob
