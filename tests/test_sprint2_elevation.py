"""Sprint 2 verification: Zero-Docker Lite Mode, 7-domain micro-kernel audit, and Tier 2 multi-file self-test."""
from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from omniharness.eval import run_tier2_multifile_selftest, verify_eval_integrity
from omniharness.interfaces import LocalWorkspaceGuard, create_omniharness_mcp_server
from omniharness.isolation import run_isolated_calc
from omniharness.kernel import Settings
from omniharness.runtime import build_lite_settings, create_lite_app
from omniharness.verify import VerifierPipeline, verify_run_receipt
from omniharness.workspace import outline_directory
from scripts.architecture_audit import run_architecture_audit


def test_seven_domain_microkernel_architecture_audit():
    report = run_architecture_audit()
    assert report["unassigned_modules"] == []
    assert report["stale_registry_entries"] == []
    assert report["duplicate_assignments"] == []
    assert report["boundary_violations"] == []
    assert report["frozen_baseline_passed"] is True
    assert report["passed"] is True
    assert set(report["domain_facades"]) == {
        "kernel",
        "runtime",
        "workspace",
        "isolation",
        "verify",
        "eval",
        "interfaces",
    }
    assert all(info["importable"] for info in report["domain_facades"].values())

    # Sanity check direct cross-domain imports work without shadowing.
    assert Settings is not None
    assert callable(LocalWorkspaceGuard)
    assert callable(create_omniharness_mcp_server)
    assert callable(run_isolated_calc)
    assert callable(outline_directory)
    assert callable(VerifierPipeline)
    assert verify_eval_integrity()["passed"] is True


def test_zero_docker_lite_mode_end_to_end_with_embedded_worker(tmp_path: Path):
    ws_dir = tmp_path / "sample-repo"
    ws_dir.mkdir()
    (ws_dir / "math_mod.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (ws_dir / ".env").write_text("TOP_SECRET=never_leak\n", encoding="utf-8")

    settings = build_lite_settings(
        data_dir=tmp_path / "lite-data",
        secret_dir=tmp_path / "lite-secrets",
        static_dir=tmp_path / "no-static",
        port=8799,
    )
    app = create_lite_app(settings, workspace_root=ws_dir, embed_worker=True, seed_mock_model=True)

    with TestClient(app, base_url="http://127.0.0.1:8799") as client:
        headers = {"X-Omni-Request": "1"}

        # 1. Lite info & honest isolation tier reporting
        info = client.get("/api/v1/lite/info")
        assert info.status_code == 200
        assert info.json()["runtime_profile"] == "lite"
        assert info.json()["docker_required"] is False
        assert info.json()["workspace_attached"] is True

        ov = client.get("/api/v1/system/overview").json()
        assert ov["runtime"]["runtime_profile"] == "lite"
        assert ov["runtime"]["isolation_tier"] == "lite_local_process"
        assert ov["runtime"]["database_dialect"] == "sqlite"

        # 2. Pre-seeded mock model + end-to-end Run processed by embedded Worker
        models = client.get("/api/v1/model-configs").json()
        assert len(models) == 1
        model_id = models[0]["id"]

        conv = client.post("/api/v1/conversations", json={"title": "Lite Smoke"}, headers=headers).json()
        sent = client.post(
            f"/api/v1/conversations/{conv['id']}/messages",
            json={
                "content": "Hello Lite Mode",
                "model_config_id": model_id,
                "client_request_id": "lite-req-1",
                "workflow_type": "chat",
            },
            headers=headers,
        )
        assert sent.status_code in (200, 201, 202)
        run_id = sent.json()["run_id"]

        deadline = time.monotonic() + 8.0
        final_run = None
        while time.monotonic() < deadline:
            r = client.get(f"/api/v1/runs/{run_id}").json()
            if r["status"] in {"completed", "failed", "cancelled", "interrupted"}:
                final_run = r
                break
            time.sleep(0.1)
        assert final_run is not None
        assert final_run["status"] == "completed"

        # 3. Host deterministic verification & verifiable receipt export work in Lite Mode
        ver = client.post(f"/api/v1/runs/{run_id}/verify", headers=headers)
        assert ver.status_code == 200
        assert ver.json()["zero_llm_calls"] is True

        receipt = client.get(f"/api/v1/runs/{run_id}/receipt").json()
        master_key = (settings.secret_dir / "master.key").read_bytes().strip()
        check = verify_run_receipt(receipt, master_key=master_key)
        assert check["valid"] is True
        assert check["hmac_status"] == "verified"

        # 4. Lite workspace outline + secret refusal + PEP 578 calc
        outline = client.get("/api/v1/lite/workspace/outline").json()
        assert [f["path"] for f in outline["files"]] == ["math_mod.py"]
        assert client.get("/api/v1/lite/workspace/read?path=.env").status_code == 400

        calc = client.post(
            "/api/v1/lite/calc",
            json={"code": "Decimal('1.1') + Decimal('2.2')"},
            headers=headers,
        ).json()
        assert calc["ok"] is True and calc["result"] == "3.3"


def test_tier2_multifile_optimization_v1_selftest_18_of_18():
    report = run_tier2_multifile_selftest(timeout_seconds=30.0)
    assert report["suite_present"] is True
    assert report["zero_paid_model_calls"] is True
    assert report["total_tasks"] == 9
    assert report["starter_failures_verified"] == 9
    assert report["reference_passes_verified"] == 9
    assert report["total_checks"] == 18
    assert report["passed_checks"] == 18
    assert report["all_passed"] is True
