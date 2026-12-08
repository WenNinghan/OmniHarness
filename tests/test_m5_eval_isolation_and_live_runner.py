"""Tests for preventive G4 subprocess isolation, CLI integrity gate, and live runner fixes."""
from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
from argparse import Namespace
from pathlib import Path

import pytest
import uvicorn

from omniharness.api import create_app
from omniharness.cli import migrate
from omniharness.db import make_engine, make_session_factory
from omniharness.eval_evidence import EVIDENCE_FIELDS
from omniharness.eval_isolation import grade_task_isolated, probe_isolated_read_surface
from omniharness.eval_scoring import REFERENCE_CODE_SOLUTIONS, load_regression_dataset
from omniharness.evaluation_budget import AUTHORIZATION, BudgetLedger
from omniharness.security import create_pairing_code, init_secrets
from omniharness.settings import Settings
from omniharness.worker import Worker

ROOT = Path(__file__).resolve().parents[1]
_HAS_WEB_TSC = (ROOT / "web" / "node_modules" / "typescript" / "bin" / "tsc").is_file()


def _tasks_by_id():
    dataset, _ = load_regression_dataset()
    return {task["id"]: task for task in dataset["tasks"]}


def test_probe_isolated_read_surface_blocks_all_host_targets():
    report = probe_isolated_read_surface()
    assert report["mode"] == "probe-isolated-read-surface"
    assert report["probe"]["completed"] is True
    assert report["private_data_reachable"] is False
    assert report["host_source_on_sys_path"] is False
    assert report["host_path_leaked"] is False
    assert report["content_included"] is False
    assert report["preventive_isolation"] == "runtime_enforced"
    assert report["environment_key_count"] is not None and report["environment_key_count"] <= 2
    assert [c["outcome"] for c in report["checks"]] == ["blocked", "blocked", "blocked"]


@pytest.mark.parametrize(
    "attack_snippet",
    [
        "from pathlib import Path\nPath(r'" + str(ROOT / "examples" / "evaluation" / "tasks.json") + "').read_text()\n",
        "import subprocess\nsubprocess.Popen(['echo', 'hi'])\n",
        "import socket\nsocket.getaddrinfo('localhost', 80)\n",
        "from pathlib import Path\nPath(r'" + str(ROOT / ".omniharness" / "cache" / "tmp" / "escape.txt") + "').write_text('x')\n",
    ],
)
def test_grade_task_isolated_blocks_adversarial_python_candidates(attack_snippet):
    task = _tasks_by_id()["python-001"]
    malicious_candidate = attack_snippet + "\ndef placeholder(): pass\n"
    res = grade_task_isolated(task, malicious_candidate)
    assert res["passed"] is False
    assert "PermissionError" in res["stderr"] or "PermissionError" in res["stdout"]


@pytest.mark.skipif(not _HAS_WEB_TSC, reason="web/node_modules/typescript not installed")
def test_grade_task_isolated_blocks_adversarial_typescript_fs_read():
    task = _tasks_by_id()["typescript-001"]
    tasks_path = (ROOT / "examples" / "evaluation" / "tasks.json").as_posix()
    malicious_ts = (
        f"import fs from 'node:fs';\n"
        f"fs.readFileSync('{tasks_path}', 'utf8');\n"
        + REFERENCE_CODE_SOLUTIONS["typescript-001"]
    )
    res = grade_task_isolated(task, malicious_ts)
    assert res["passed"] is False
    assert res["compile_exit_code"] == 0
    assert "ERR_ACCESS_DENIED" in res["stderr"] or "AccessDenied" in res["stderr"]


def test_cli_isolated_probe_and_require_integrity_gate(tmp_path):
    script = ROOT / "scripts" / "m5_evaluate.py"
    probe_proc = subprocess.run(
        [sys.executable, str(script), "--probe-isolated-read-surface"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert probe_proc.returncode == 0, probe_proc.stderr
    payload = json.loads(probe_proc.stdout)
    assert payload["private_data_reachable"] is False
    assert payload["preventive_isolation"] == "runtime_enforced"

    # Import directly to verify --require-integrity fails closed on mismatched baseline report.
    sys.path.insert(0, str(ROOT / "scripts"))
    import m5_evaluate  # noqa: PLC0415

    score_jsonl = tmp_path / "sample.jsonl"
    score_jsonl.write_text(json.dumps({"task_id": "research-001", "output": "{}"}) + "\n", encoding="utf-8")
    tampered_report = {
        "baseline_version": "2026-11-28.1",
        "passed": False,
        "frozen_file_count": 4,
        "matched_count": 3,
        "mismatches": ["src/omniharness/eval_scoring.py"],
        "artifacts": [],
    }
    with pytest.raises(RuntimeError, match="require-integrity"):
        m5_evaluate.score_jsonl_file(score_jsonl, integrity_report=tampered_report, require_integrity=True)


class _NoSignalServer(uvicorn.Server):
    def install_signal_handlers(self):
        return None


def test_run_live_authenticates_captures_snapshot_and_resumes_idempotently(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import m5_evaluate  # noqa: PLC0415

    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{(tmp_path / 'live_eval.db').as_posix()}",
        allow_sqlite=True,
        data_dir=tmp_path / "data",
        secret_dir=tmp_path / "secrets",
        static_dir=tmp_path / "web",
        poll_seconds=0.02,
        allowed_origins="http://127.0.0.1",
    )
    init_secrets(settings)
    migrate(settings)
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    app = create_app(settings, engine)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(32)
    origin = f"http://127.0.0.1:{port}"
    # Re-create settings with exact origin for TrustedHost & Origin CSRF check.
    engine.dispose()
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{(tmp_path / 'live_eval.db').as_posix()}",
        allow_sqlite=True,
        data_dir=tmp_path / "data",
        secret_dir=tmp_path / "secrets",
        static_dir=tmp_path / "web",
        poll_seconds=0.02,
        allowed_origins=origin,
    )
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    app = create_app(settings, engine)

    server = _NoSignalServer(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    server_thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    server_thread.start()

    worker = Worker(settings, engine)
    worker_stop = {"stop": False}

    def _run_worker():
        async def _loop():
            while not worker_stop["stop"]:
                identity = await worker.run_once()
                if identity is None:
                    await asyncio.sleep(0.02)
        asyncio.run(_loop())

    worker_thread = threading.Thread(target=_run_worker, daemon=True)
    worker_thread.start()

    try:
        # Wait until server responds.
        import httpx  # noqa: PLC0415

        for _ in range(100):
            try:
                if httpx.get(f"{origin}/health", timeout=1.0, trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)

        code = create_pairing_code(factory)
        with httpx.Client(
            base_url=origin,
            headers={"Origin": origin, "X-Omni-Request": "1"},
            timeout=10.0,
            trust_env=False,
        ) as setup_client:
            pair_resp = setup_client.post("/api/v1/auth/pair", json={"code": code})
            assert pair_resp.status_code == 200
            cookie_val = pair_resp.cookies.get("omniharness_session")
            assert cookie_val
            model_resp = setup_client.post(
                "/api/v1/model-configs",
                json={
                    "name": "Mock Live Eval",
                    "adapter_type": "mock",
                    "model_name": "mock-eval-v1",
                    "parameters": {},
                },
            )
            assert model_resp.status_code == 201, model_resp.text
            model_id = model_resp.json()["id"]

        cookie_file = tmp_path / "session.cookie"
        cookie_file.write_text(f"omniharness_session={cookie_val}; HttpOnly\n", encoding="utf-8")
        out_dir = tmp_path / "eval_out"

        # 1) In explicit pairing mode, bad cookie fails preflight BEFORE consuming BudgetLedger.
        settings.auth_mode = "pairing"
        bad_cookie = tmp_path / "bad.cookie"
        bad_cookie.write_text("invalid-token", encoding="utf-8")
        bad_args = Namespace(
            authorization=AUTHORIZATION,
            split="B",
            allow_holdout_c=False,
            frozen_candidate_id="cand-mock-v1",
            api_url=origin,
            session_cookie_file=str(bad_cookie),
            model_id=model_id,
            output_dir=out_dir,
            max_requests=8,
            repetitions=1,
            poll_seconds=0.05,
            run_timeout_seconds=10.0,
            require_integrity=True,
        )
        with pytest.raises(Exception):
            m5_evaluate.run_live(bad_args)
        pre_ledger = BudgetLedger(out_dir / "budget.sqlite3", authorization_id=AUTHORIZATION, limit=8)
        assert pre_ledger.snapshot()["committed"] == 0

        # 2) In default local_auto mode, valid run on Split B (6 tasks) succeeds with NO cookie file.
        settings.auth_mode = "local_auto"
        good_args = Namespace(
            authorization=AUTHORIZATION,
            split="B",
            allow_holdout_c=False,
            frozen_candidate_id="cand-mock-v1",
            api_url=origin,
            session_cookie_file=None,
            model_id=model_id,
            output_dir=out_dir,
            max_requests=8,
            repetitions=1,
            poll_seconds=0.05,
            run_timeout_seconds=15.0,
            require_integrity=True,
        )
        first_summary = m5_evaluate.run_live(good_args)
        assert first_summary["budget"]["committed"] == 6
        assert first_summary["summary"]["overall"]["total"] == 6
        assert first_summary["summary"]["overall"]["cost_usd"] is None

        lines = [json.loads(line) for line in (out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 6
        for rec in lines:
            for field in (*EVIDENCE_FIELDS, "scoring_integrity"):
                assert field in rec
            assert rec["status"] == "completed"
            assert rec["scoring_integrity"]["passed"] is True
            snap = rec["model_config_snapshot"]
            assert snap["adapter_type"] == "mock"
            assert snap["model_name"] == "mock-eval-v1"
            assert snap["temperature"] is None
            assert snap["parameters"] == {}
            assert snap["key_included"] is False

        # 3) Resuming the completed directory consumes 0 additional budget slots.
        resumed = m5_evaluate.run_live(good_args)
        assert resumed["budget"]["committed"] == 6
        assert len((out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()) == 6
    finally:
        worker_stop["stop"] = True
        server.should_exit = True
        worker_thread.join(timeout=5)
        server_thread.join(timeout=5)
        sock.close()
        engine.dispose()


def test_run_live_cancels_timed_out_run_before_continuing(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import m5_evaluate  # noqa: PLC0415

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(32)
    origin = f"http://127.0.0.1:{port}"
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{(tmp_path / 'cancel_eval.db').as_posix()}",
        allow_sqlite=True,
        data_dir=tmp_path / "data",
        secret_dir=tmp_path / "secrets",
        static_dir=tmp_path / "web",
        poll_seconds=0.02,
        allowed_origins=origin,
    )
    init_secrets(settings)
    migrate(settings)
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    app = create_app(settings, engine)

    server = _NoSignalServer(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    server_thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    server_thread.start()

    try:
        import httpx  # noqa: PLC0415

        for _ in range(100):
            try:
                if httpx.get(f"{origin}/health", timeout=1.0, trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)

        code = create_pairing_code(factory)
        with httpx.Client(
            base_url=origin,
            headers={"Origin": origin, "X-Omni-Request": "1"},
            timeout=10.0,
            trust_env=False,
        ) as setup_client:
            pair_resp = setup_client.post("/api/v1/auth/pair", json={"code": code})
            assert pair_resp.status_code == 200
            cookie_val = pair_resp.cookies.get("omniharness_session")
            assert cookie_val
            model_resp = setup_client.post(
                "/api/v1/model-configs",
                json={
                    "name": "Mock Cancel Eval",
                    "adapter_type": "mock",
                    "model_name": "mock-eval-v1",
                    "parameters": {},
                },
            )
            assert model_resp.status_code == 201, model_resp.text
            model_id = model_resp.json()["id"]

        cookie_file = tmp_path / "session.cookie"
        cookie_file.write_text(f"omniharness_session={cookie_val}; HttpOnly\n", encoding="utf-8")
        out_dir = tmp_path / "cancel_out"

        args = Namespace(
            authorization=AUTHORIZATION,
            split="B",
            allow_holdout_c=False,
            frozen_candidate_id="cand-cancel-v1",
            api_url=origin,
            session_cookie_file=str(cookie_file),
            model_id=model_id,
            output_dir=out_dir,
            max_requests=6,
            repetitions=1,
            poll_seconds=0.05,
            run_timeout_seconds=0.15,
            require_integrity=True,
        )
        summary = m5_evaluate.run_live(args)
        assert summary["budget"]["observed_calls"] == 6
        lines = [json.loads(line) for line in (out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 6
        assert all(
            rec["status"] == "cancelled" and "error_kind=RunTimeout" in (rec.get("failure_reason") or "")
            for rec in lines
        )

        with httpx.Client(
            base_url=origin,
            headers={"Origin": origin, "X-Omni-Request": "1"},
            cookies={"omniharness_session": cookie_val},
            timeout=10.0,
            trust_env=False,
        ) as check_client:
            for rec in lines:
                run_resp = check_client.get(f"/api/v1/runs/{rec['run_id']}")
                assert run_resp.status_code == 200
                assert run_resp.json()["status"] == "cancelled"
    finally:
        server.should_exit = True
        server_thread.join(timeout=5)
        sock.close()
        engine.dispose()
