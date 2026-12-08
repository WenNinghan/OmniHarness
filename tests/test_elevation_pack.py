"""Comprehensive offline verification for the OmniHarness v0.2 Elevation Pack.

Covers deterministic VerifierPlugin pipeline, workspace_outline, PEP 578
sandbox_calc, verifiable .omnirun.json receipts, run-level reverse rollback,
MCP Server, Python SDK, CLI subcommands, HarnessBench, and G5 Pareto/Wilson CI.
Zero external paid model calls; zero frozen baseline mutations.
"""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from omniharness.api import create_app
from omniharness.cli import main as cli_main
from omniharness.db import make_engine, make_session_factory
from omniharness.harness_bench import discover_tier2_workspace_tasks, run_chaos_epistemic_suite
from omniharness.mcp_server import create_omniharness_mcp_server
from omniharness.models import (
    ArtifactVersion,
    Conversation,
    Message,
    ModelConfig,
    Provider,
    Run,
    RunEvent,
    ToolOperation,
    Workspace,
)
from omniharness.plugins import API_VERSION, PluginManifest
from omniharness.receipt import verify_run_receipt
from omniharness.sandbox_calc import run_isolated_calc
from omniharness.sdk import (
    LocalWorkspaceGuard,
    calc_isolated,
    outline_workspace,
    verify_delivery,
    verify_receipt_file,
    verify_research_output,
)
from omniharness.security import init_secrets
from omniharness.settings import Settings
from omniharness.strategy_advisor import compute_g5_metrics
from omniharness.verifiers import (
    ClaimConsistencyVerifier,
    CodeGateVerifier,
    ResearchGroundingVerifier,
    VerifierPipeline,
)
from omniharness.workspace_broker import create_broker_app
from omniharness.workspace_io import DictWorkspaceRegistry, WorkspaceGrant, WorkspaceIO

# ---------------------------------------------------------------------------
# 1. Deterministic VerifierPlugin Pipeline
# ---------------------------------------------------------------------------


async def test_code_gate_verifier_catches_scope_syntax_exports_and_masking():
    verifier = CodeGateVerifier()
    clean = await verifier.verify(
        {
            "tool_operations": [
                {
                    "id": "op1",
                    "tool_name": "workspace_patch",
                    "status": "completed",
                    "parameters": {"path": "src/a.py"},
                    "result": {"path": "src/a.py", "sha256": "a" * 64},
                },
                {
                    "id": "op2",
                    "tool_name": "run_command",
                    "status": "completed",
                    "parameters": {"command": "pytest -q"},
                    "result": {"exit_code": 0},
                },
            ],
            "baseline_sources": {"src/a.py": "def keep_me(x):\n    return x\n"},
            "patched_sources": {"src/a.py": "def keep_me(x):\n    return x + 1\n"},
        },
        {"allowed_write_paths": ["src/a.py"], "require_command_evidence": True},
    )
    assert clean["status"] == "PASS"
    assert clean["findings"] == []

    broken = await verifier.verify(
        {
            "tool_operations": [
                {
                    "id": "op1",
                    "tool_name": "workspace_patch",
                    "status": "completed",
                    "parameters": {"path": "src/unauthorized.py"},
                    "result": {"path": "src/unauthorized.py"},
                },
                {
                    "id": "op2",
                    "tool_name": "run_command",
                    "status": "completed",
                    "parameters": {"command": "pytest -q; echo ok"},
                    "result": {"exit_code": 0},
                },
                {
                    "id": "op3",
                    "tool_name": "run_command",
                    "status": "uncertain",
                    "parameters": {"command": "pytest -q"},
                    "result": {},
                },
            ],
            "baseline_sources": {"src/a.py": "def exported_fn():\n    return 1\n"},
            "patched_sources": {
                "src/a.py": "def renamed_fn():\n    return 1\n",
                "src/bad.py": "def broken(:\n",
            },
        },
        {"allowed_write_paths": ["src/a.py"]},
    )
    assert broken["status"] == "FAIL"
    codes = {f["code"] for f in broken["findings"]}
    assert {
        "WRITE_SCOPE_VIOLATION",
        "COMPOUND_EXIT_MASKING",
        "UNCERTAIN_TOOL_OPERATION",
        "EXPORT_SIGNATURE_BROKEN",
        "PYTHON_SYNTAX_ERROR",
    }.issubset(codes)


async def test_research_grounding_verifier_checks_citations_cutoff_and_nulls():
    docs = [
        {"document_id": "d1", "timestamp": "2026-03-01", "lines": ["alpha=1.25", "beta=3.60"]},
        {"document_id": "d2", "timestamp": "2026-08-01", "lines": ["post-cutoff update=99"]},
    ]
    good = await ResearchGroundingVerifier().verify(
        {
            "documents": docs,
            "answer_json": {
                "status": "PASS",
                "total": 4.85,
                "citations": ["d1:1", "d1:2"],
                "pending_item": {"status": "UNVERIFIED", "value": None},
            },
        },
        {"cutoff": "2026-06-30"},
    )
    assert good["status"] == "PASS"
    assert good["metrics"]["grounding_score"] == 1.0

    bad = await ResearchGroundingVerifier().verify(
        {
            "documents": docs,
            "answer_json": {
                "status": "success",
                "bad_ref": "ghost:1",
                "oob_ref": "d1:99",
                "late_ref": "d2:1",
                "hallucinated": {"status": "DISPUTED", "value": 12.5},
            },
        },
        {"cutoff": "2026-06-30"},
    )
    assert bad["status"] == "FAIL"
    codes = {f["code"] for f in bad["findings"]}
    assert {
        "NON_CANONICAL_STATUS_ENUM",
        "FABRICATED_CITATION_DOC",
        "CITATION_LINE_OUT_OF_RANGE",
        "POST_CUTOFF_LEAKAGE",
        "UNVERIFIED_NUMERIC_FABRICATION",
    }.issubset(codes)


async def test_claim_consistency_and_failing_plugin_fail_closed():
    class CrashingVerifier:
        manifest = PluginManifest(
            id="test-crashing-verifier",
            name="Crashing",
            version="1.0.0",
            kind="verifier",
            api_version=API_VERSION,
        )

        async def verify(self, artifact, requirements):
            raise RuntimeError("boom")

    pipeline = VerifierPipeline([ClaimConsistencyVerifier(), CrashingVerifier()], include_plugins=False)
    report = await pipeline.run(
        {
            "answer_text": "All tests passed! No issues.",
            "tool_operations": [
                {"id": "op-uncertain", "tool_name": "run_command", "status": "uncertain", "parameters": {}, "result": {}}
            ],
        }
    )
    assert report["overall_status"] == "FAIL"
    all_codes = {f["code"] for r in report["results"] for f in r["findings"]}
    assert "UNEXECUTED_TEST_CLAIM" in all_codes
    assert "UNDISCLOSED_UNCERTAIN_OPERATION" in all_codes
    assert "VERIFIER_EXECUTION_ERROR" in all_codes


# ---------------------------------------------------------------------------
# 2. Workspace Outline + Broker Integration & Isolated Calc
# ---------------------------------------------------------------------------


def test_workspace_outline_and_broker_endpoint(tmp_path: Path):
    ws = tmp_path / "repo"
    storage = tmp_path / "storage"
    ws.mkdir()
    (ws / "mod.py").write_text(
        '__all__ = ["Widget", "compute"]\n\nclass Widget:\n    def render(self, x: int) -> str:\n        return str(x)\n\nasync def compute(a: int, b: int = 2) -> int:\n    return a + b\n',
        encoding="utf-8",
    )
    (ws / "util.ts").write_text(
        "export interface Item { id: string }\nexport function formatItem(item: Item) { return item.id }\n",
        encoding="utf-8",
    )
    (ws / ".env").write_text("SECRET_KEY=do_not_expose\n", encoding="utf-8")

    direct = outline_workspace(ws)
    paths = [item["path"] for item in direct["files"]]
    assert paths == ["mod.py", "util.ts"]
    assert ".env" not in paths
    py_entry = direct["files"][0]
    assert py_entry["exports"] == ["Widget", "compute"]
    assert any(s["kind"] == "class" and s["name"] == "Widget" for s in py_entry["symbols"])
    assert any(s["kind"] == "async_function" and s["name"] == "compute" for s in py_entry["symbols"])

    grant = WorkspaceGrant(
        workspace_id="ws1",
        instance_id="inst1",
        root=str(ws),
        version=1,
        read_allow=(".",),
        write_allow=(".",),
        enabled=True,
    )
    io = WorkspaceIO(DictWorkspaceRegistry([grant]), storage, protected_roots=(storage,))
    broker_app = create_broker_app(io, instance_id="inst1", service_key="k" * 40)
    client = TestClient(broker_app)
    resp = client.post(
        "/workspaces/ws1/outline",
        json={"policy_version": 1, "path_prefix": ".", "max_files": 20},
        headers={"Authorization": "Bearer " + "k" * 40, "X-Omni-Instance": "inst1"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["files_outlined"] == 2
    assert [f["path"] for f in body["files"]] == ["mod.py", "util.ts"]


def test_sandbox_calc_precision_and_escape_containment():
    res = calc_isolated(
        "total = sum(Decimal(str(v)) for v in items)\nresult = total.quantize(Decimal('0.01'))",
        variables={"items": ["0.1", "0.2", "4.55"]},
    )
    assert res["ok"] is True
    assert res["result"] == "4.85"

    # Static AST blocks dangerous imports/calls/dunders.
    for payload in (
        "import os; os.getcwd()",
        "import subprocess; subprocess.Popen(['cmd'])",
        "open('pyproject.toml').read()",
        "().__class__.__base__.__subclasses__()",
    ):
        blocked = run_isolated_calc(payload)
        assert blocked["ok"] is False
        assert blocked["error_code"] == "CALC_POLICY_BLOCKED"

    # Runtime PEP 578 audit hook blocks network and host file access even if AST check is skipped.
    sock = run_isolated_calc("import socket; socket.getaddrinfo('localhost', 80)", bypass_ast_for_audit_test=True)
    assert sock["ok"] is False
    host_read = run_isolated_calc(
        "open('examples/evaluation/tasks.json', 'r').read()",
        bypass_ast_for_audit_test=True,
    )
    assert host_read["ok"] is False


# ---------------------------------------------------------------------------
# 3. Verifiable Receipt + Host Verify API + Run-Level Reverse Rollback
# ---------------------------------------------------------------------------


def _make_test_app_and_db(tmp_path: Path):
    data_dir = tmp_path / "data"
    secret_dir = tmp_path / "secrets"
    data_dir.mkdir()
    secret_dir.mkdir()
    db_file = data_dir / "test.sqlite"
    broker_key = secret_dir / "broker-test.key"
    broker_key.write_text("k" * 48, encoding="utf-8")
    settings = Settings(
        database_url=f"sqlite:///{db_file.as_posix()}",
        allow_sqlite=True,
        enable_agent=False,
        data_dir=data_dir,
        secret_dir=secret_dir,
        static_dir=tmp_path / "no-static",
        auth_mode="local_auto",
        enable_tools=True,
        workspace_broker_url="http://127.0.0.1:19999",
        workspace_service_key_file=broker_key,
        instance_id="testinst",
    )
    init_secrets(settings)
    engine = make_engine(settings)
    from omniharness.db import Base

    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    app = create_app(settings)
    return app, settings, factory, engine


def test_receipt_verify_and_run_level_reverse_rollback_end_to_end(tmp_path: Path):
    app, settings, factory, engine = _make_test_app_and_db(tmp_path)
    ws_dir = tmp_path / "project"
    broker_storage = tmp_path / "broker-storage"
    ws_dir.mkdir()
    (ws_dir / "demo.py").write_text("X = 1\n", encoding="utf-8")

    grant = WorkspaceGrant(
        workspace_id="ws-rb",
        instance_id="testinst",
        root=str(ws_dir),
        version=1,
        read_allow=(".",),
        write_allow=(".",),
        enabled=True,
    )
    ws_io = WorkspaceIO(
        DictWorkspaceRegistry([grant]),
        broker_storage,
        protected_roots=(broker_storage,),
        require_write_lease=lambda *_: None,
    )
    r0 = ws_io.read("ws-rb", "testinst", 1, "demo.py")
    p1 = ws_io.patch(
        "ws-rb", "testinst", 1, path="demo.py", content="X = 2\n",
        expected_sha256=r0["sha256"], operation_id="op-patch-1", run_id="run-1",
    )
    p2 = ws_io.patch(
        "ws-rb", "testinst", 1, path="demo.py", content="X = 3\n",
        expected_sha256=p1["sha256"], operation_id="op-patch-2", run_id="run-1",
    )
    assert (ws_dir / "demo.py").read_text(encoding="utf-8") == "X = 3\n"

    with factory.begin() as db:
        provider = Provider(id="prov-1", adapter_type="mock", base_url=None, encrypted_api_key=None, enabled=True)
        model = ModelConfig(id="mod-1", provider_id="prov-1", name="Mock", model_name="mock-v1")
        ws_row = Workspace(
            id="ws-rb", name="Demo", host_path=str(ws_dir), policy_version=1, enabled=True,
        )
        conv = Conversation(id="conv-1", title="Test")
        run = Run(
            id="run-1",
            conversation_id="conv-1",
            model_config_id="mod-1",
            workspace_id="ws-rb",
            model_label="Mock",
            ordinal=1,
            client_request_id="req-1",
            status="completed",
            mode="agent",
            workflow_version="stage-agent-v4",
            config_snapshot={
                "workspace": {
                    "id": "ws-rb",
                    "policy_version": 1,
                    "broker_endpoint": settings.workspace_broker_url,
                    "grant": {"instance_id": settings.instance_id},
                }
            },
            usage={"input_tokens": 200, "output_tokens": 80, "total_tokens": 280},
            next_event_sequence=3,
        )
        db.add_all([provider, ws_row, conv])
        db.flush()
        db.add(model)
        db.flush()
        db.add(run)
        db.flush()
        t0 = datetime(2026, 12, 8, 7, 0, 0, tzinfo=timezone.utc)
        db.add_all(
            [
                Message(id="m-u", conversation_id="conv-1", run_id="run-1", role="user", content="Update X"),
                Message(id="m-a", conversation_id="conv-1", run_id="run-1", role="assistant", content="已更新 demo.py，运行 pytest 退出码 0。"),
                RunEvent(id="ev-1", run_id="run-1", sequence_number=1, event_type="run.created", payload={}),
                RunEvent(id="ev-2", run_id="run-1", sequence_number=2, event_type="run.completed", payload={}),
                ToolOperation(
                    id="op-patch-1",
                    run_id="run-1",
                    task_id="t1",
                    tool_call_id="tc-1",
                    tool_name="workspace_patch",
                    tool_version="builtin-workspace-v1",
                    parameters={"path": "demo.py", "content": "X = 2\n", "expected_sha256": r0["sha256"]},
                    binding_fingerprint="1" * 64,
                    status="completed",
                    result=p1,
                    created_at=t0,
                ),
                ToolOperation(
                    id="op-patch-2",
                    run_id="run-1",
                    task_id="t1",
                    tool_call_id="tc-2",
                    tool_name="workspace_patch",
                    tool_version="builtin-workspace-v1",
                    parameters={"path": "demo.py", "content": "X = 3\n", "expected_sha256": p1["sha256"]},
                    binding_fingerprint="2" * 64,
                    status="completed",
                    result=p2,
                    created_at=t0 + timedelta(seconds=1),
                ),
                ToolOperation(
                    id="op-cmd-1",
                    run_id="run-1",
                    task_id="t1",
                    tool_call_id="tc-3",
                    tool_name="run_command",
                    tool_version="builtin-workspace-v1",
                    parameters={"command": "pytest -q"},
                    binding_fingerprint="3" * 64,
                    status="completed",
                    result={"exit_code": 0},
                    created_at=t0 + timedelta(seconds=2),
                ),
                ArtifactVersion(
                    id="11111111-1111-1111-1111-111111111111",
                    run_id="run-1",
                    operation_id="op-cmd-1",
                    workspace_id="ws-rb",
                    kind="command_log",
                    name="stdout.log",
                    storage_path="dummy",
                    sha256="c" * 64,
                    size_bytes=12,
                    metadata_json={"complete": True},
                ),
            ]
        )

    client = TestClient(app, base_url="http://127.0.0.1:8787")
    headers = {"X-Omni-Request": "1"}

    # 1. Host deterministic verification API
    ver_resp = client.post("/api/v1/runs/run-1/verify", headers=headers)
    assert ver_resp.status_code == 200
    ver = ver_resp.json()
    assert ver["overall_status"] == "PASS"
    assert ver["zero_llm_calls"] is True

    # 2. Export verifiable execution receipt & check tamper detection
    rec_resp = client.get("/api/v1/runs/run-1/receipt")
    assert rec_resp.status_code == 200
    receipt = rec_resp.json()
    receipt_text = json.dumps(receipt, ensure_ascii=False)
    assert str(ws_dir) not in receipt_text  # zero host path leak
    assert receipt["payload"]["usage"]["cost_usd"] is None
    assert receipt["payload"]["event_chain"]["count"] == 2

    master_key_file = settings.secret_dir / "master.key"
    master_key = master_key_file.read_bytes().strip()
    verified = verify_run_receipt(receipt, master_key=master_key)
    assert verified["valid"] is True
    assert verified["tampered"] is False
    assert verified["hmac_status"] == "verified"

    tampered = deepcopy(receipt)
    tampered["payload"]["usage"]["output_tokens"] = 999
    tampered_check = verify_run_receipt(tampered, master_key=master_key)
    assert tampered_check["valid"] is False
    assert tampered_check["tampered"] is True

    # Also test receipt CLI verification via SDK helper
    receipt_file = tmp_path / "run-1.omnirun.json"
    receipt_file.write_text(json.dumps(receipt), encoding="utf-8")
    assert verify_receipt_file(receipt_file, master_key_path=master_key_file)["valid"] is True

    # 3. Transactional run-level reverse rollback (rolls back op-patch-2 then op-patch-1 -> restores X = 1)
    async def fake_broker_request(workspace_id, policy_version, action, **payload):
        if action == "read":
            return ws_io.read(workspace_id, "testinst", policy_version, payload["path"])
        if action == "rollback":
            return ws_io.rollback(workspace_id, "testinst", policy_version, **payload)
        raise AssertionError(f"Unexpected action {action}")

    with patch("omniharness.m4_rollback.BrokerClient.request", new=AsyncMock(side_effect=fake_broker_request)):
        rb_resp = client.post(
            "/api/v1/runs/run-1/rollback-all",
            json={"acknowledge_manual_rollback": True, "client_request_id": "rb-all-1"},
            headers=headers,
        )
    assert rb_resp.status_code == 200
    assert rb_resp.json()["rolled_back_count"] == 2
    assert (ws_dir / "demo.py").read_text(encoding="utf-8") == "X = 1\n"

    # 4. System overview exposes built-in deterministic verifiers
    ov = client.get("/api/v1/system/overview").json()
    verifier_ids = {item["id"] for item in ov.get("verifiers", [])}
    assert {
        "builtin-code-gate-verifier",
        "builtin-research-grounding-verifier",
        "builtin-claim-consistency-verifier",
    }.issubset(verifier_ids)
    engine.dispose()


# ---------------------------------------------------------------------------
# 4. MCP Server, SDK, CLI, HarnessBench & G5 Wilson CI / Pareto Frontier
# ---------------------------------------------------------------------------


async def test_omniharness_mcp_server_readonly_and_optin_write(tmp_path: Path):
    ws = tmp_path / "mcp-ws"
    storage = tmp_path / "mcp-storage"
    ws.mkdir()
    (ws / "hello.py").write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n", encoding="utf-8")

    ro_server = create_omniharness_mcp_server(ws, allow_write=False, storage_root=storage / "ro")
    ro_tools = {t.name for t in await ro_server.list_tools()}
    assert "workspace_outline" in ro_tools
    assert "sandbox_calc" in ro_tools
    assert "verify_receipt" in ro_tools
    assert "workspace_patch" not in ro_tools
    assert "workspace_rollback" not in ro_tools

    raw_calc = await ro_server.call_tool("sandbox_calc", {"code": "Decimal('1.2') + Decimal('2.3')"})
    calc_text = raw_calc[0].text if isinstance(raw_calc, list) else raw_calc.content[0].text
    assert json.loads(calc_text)["result"] == "3.5"

    rw_server = create_omniharness_mcp_server(ws, allow_write=True, storage_root=storage / "rw")
    rw_tools = {t.name for t in await rw_server.list_tools()}
    assert "workspace_patch" in rw_tools
    assert "workspace_rollback" in rw_tools

    read_out = await rw_server.call_tool("workspace_read", {"path": "hello.py"})
    read_text = read_out[0].text if isinstance(read_out, list) else read_out.content[0].text
    sha = json.loads(read_text)["sha256"]

    patch_out = await rw_server.call_tool(
        "workspace_patch",
        {
            "path": "hello.py",
            "expected_sha256": sha,
            "edits": [{"target": "hi {name}", "replacement": "hello {name}"}],
            "operation_id": "mcp-op-1",
        },
    )
    patch_text = patch_out[0].text if isinstance(patch_out, list) else patch_out.content[0].text
    patch_data = json.loads(patch_text)
    assert "hello {name}" in (ws / "hello.py").read_text(encoding="utf-8")

    rb_out = await rw_server.call_tool(
        "workspace_rollback",
        {"operation_id": "mcp-op-1", "expected_current_sha256": patch_data["sha256"]},
    )
    rb_text = rb_out[0].text if isinstance(rb_out, list) else rb_out.content[0].text
    assert json.loads(rb_text)["restored_sha256"] == sha
    assert "hi {name}" in (ws / "hello.py").read_text(encoding="utf-8")


def test_harness_bench_chaos_and_tier2_discovery_and_cli(capsys, tmp_path: Path):
    tier2 = discover_tier2_workspace_tasks()
    assert tier2["suite_present"] is True
    assert tier2["task_count"] >= 9

    chaos = run_chaos_epistemic_suite()
    assert chaos["zero_paid_model_calls"] is True
    assert chaos["total_probes"] == 7
    assert chaos["passed_probes"] == 7
    assert chaos["all_passed"] is True

    # SDK synchronous convenience wrappers
    ver = verify_research_output(
        {"status": "PASS", "ref": "d1:1"},
        [{"document_id": "d1", "lines": ["fact"]}],
    )
    assert ver["overall_status"] == "PASS"
    deliv = verify_delivery(
        answer_text="已运行 pytest 并通过",
        tool_operations=[{"id": "op1", "tool_name": "run_command", "status": "completed", "parameters": {"command": "pytest"}, "result": {"exit_code": 0}}],
    )
    assert deliv["overall_status"] == "PASS"

    # CLI standalone calc & outline smoke
    cli_main(["calc", "Decimal('2.5') * Decimal('4')"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["result"] == "10.0"

    guard = LocalWorkspaceGuard(tmp_path, storage_root=tmp_path / "_st")
    assert guard.list()["entries"] == []


def test_g5_wilson_ci95_and_pareto_frontier():
    records = [
        # Arm A: 100% pass, 1000 tokens -> Pareto optimal (dominates Arm B)
        {"arm_id": "mA::rc1", "model_name": "mA", "candidate_profile": "rc1", "task_id": "python-001", "split": "A", "category": "python", "repeat": 1, "status": "completed", "passed": True, "total_tokens": 1000, "duration_seconds": 1.0, "failed_check_names": []},
        {"arm_id": "mA::rc1", "model_name": "mA", "candidate_profile": "rc1", "task_id": "python-002", "split": "A", "category": "python", "repeat": 1, "status": "completed", "passed": True, "total_tokens": 1000, "duration_seconds": 1.0, "failed_check_names": []},
        # Arm B: 50% pass, 4000 tokens -> Dominated by Arm A
        {"arm_id": "mB::base", "model_name": "mB", "candidate_profile": "base", "task_id": "python-001", "split": "A", "category": "python", "repeat": 1, "status": "completed", "passed": True, "total_tokens": 2000, "duration_seconds": 2.0, "failed_check_names": []},
        {"arm_id": "mB::base", "model_name": "mB", "candidate_profile": "base", "task_id": "python-002", "split": "A", "category": "python", "repeat": 1, "status": "completed", "passed": False, "total_tokens": 2000, "duration_seconds": 2.0, "failed_check_names": ["assert"]},
        # Arm C: 50% pass, 400 tokens (eff 800 < 1000) -> Tradeoff arm on Pareto frontier
        {"arm_id": "mC::tiny", "model_name": "mC", "candidate_profile": "tiny", "task_id": "python-001", "split": "A", "category": "python", "repeat": 1, "status": "completed", "passed": True, "total_tokens": 200, "duration_seconds": 0.5, "failed_check_names": []},
        {"arm_id": "mC::tiny", "model_name": "mC", "candidate_profile": "tiny", "task_id": "python-002", "split": "A", "category": "python", "repeat": 1, "status": "completed", "passed": False, "total_tokens": 200, "duration_seconds": 0.5, "failed_check_names": ["assert"]},
    ]
    metrics = compute_g5_metrics(records)
    assert metrics["overall"]["pass_rate_ci95"]["method"] == "wilson_95"
    assert 0.0 <= metrics["overall"]["pass_rate_ci95"]["low"] <= metrics["overall"]["pass_rate"] <= metrics["overall"]["pass_rate_ci95"]["high"] <= 1.0
    frontier = set(metrics["pareto_frontier_arm_ids"])
    assert frontier == {"mA::rc1", "mC::tiny"}
    by_arm = {a["arm_id"]: a for a in metrics["arms"]}
    assert by_arm["mA::rc1"]["pareto_optimal"] is True
    assert by_arm["mC::tiny"]["pareto_optimal"] is True
    assert by_arm["mB::base"]["pareto_optimal"] is False
