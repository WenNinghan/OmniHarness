"""Tests for surgical hunk workspace_patch (edits), rollback compatibility & scoped search."""
from __future__ import annotations

import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from omniharness.m4_tools import PatchArguments, PatchArgumentsV8, SearchArguments
from omniharness.workspace_broker import create_broker_app
from omniharness.workspace_io import (
    DictWorkspaceRegistry,
    WorkspaceError,
    WorkspaceGrant,
    WorkspaceIO,
    apply_patch_edits,
)


def _setup_io(tmp_path):
    root = tmp_path / "workspace"
    (root / "src").mkdir(parents=True)
    (root / "docs").mkdir(parents=True)
    (root / "src" / "main.py").write_bytes(b"def greet():\r\n    return 'hello'\r\n\r\ndef bye():\r\n    return 'bye'\r\n")
    (root / "src" / "dup.py").write_text("x = 1\nx = 1\ny = 2\n", encoding="utf-8", newline="")
    (root / "docs" / "notes.md").write_text("Greet Notes\nSecond LINE\n", encoding="utf-8", newline="")
    framework = tmp_path / "framework"
    framework.mkdir()
    registry = DictWorkspaceRegistry([
        WorkspaceGrant("ws-1", "local", str(root), write_allow=("src",)),
    ])
    io = WorkspaceIO(
        registry,
        tmp_path / "storage",
        protected_roots=(framework,),
        require_write_lease=lambda *_: None,
    )
    return io, root


def test_apply_patch_edits_handles_crlf_and_rejects_missing_or_ambiguous():
    crlf_doc = "line1\r\nold_val = 1\r\nline3\r\n"
    updated = apply_patch_edits(crlf_doc, [{"target": "old_val = 1\nline3", "replacement": "new_val = 2\nline3"}])
    assert updated == "line1\r\nnew_val = 2\r\nline3\r\n"

    secret_probe = "SECRET_CANARY_MUST_NOT_ECHO"
    with pytest.raises(WorkspaceError) as missing:
        apply_patch_edits(crlf_doc, [{"target": secret_probe, "replacement": "x"}])
    assert missing.value.code == "edit_target_not_found"
    assert secret_probe not in missing.value.message

    dup_doc = "item = 1\nother = 2\nitem = 1\n"
    with pytest.raises(WorkspaceError) as ambig:
        apply_patch_edits(dup_doc, [{"target": "item = 1", "replacement": "item = 9"}])
    assert ambig.value.code == "edit_target_ambiguous"

    replaced_all = apply_patch_edits(dup_doc, [{"target": "item = 1", "replacement": "item = 9", "replace_all": True}])
    assert replaced_all == "item = 9\nother = 2\nitem = 9\n"


def test_workspace_io_surgical_patch_and_manual_rollback_roundtrip(tmp_path):
    io, root = _setup_io(tmp_path)
    before = io.read("ws-1", "local", 1, "src/main.py")
    before_bytes = (root / "src" / "main.py").read_bytes()

    res = io.patch(
        "ws-1",
        "local",
        1,
        path="src/main.py",
        edits=[
            {"target": "return 'hello'", "replacement": "return 'hi'"},
            {"target": "return 'bye'", "replacement": "return 'cya'"},
        ],
        expected_sha256=before["sha256"],
        operation_id="op-edits-1",
        run_id="run-edits",
    )
    assert res["state"] == "completed"
    assert res["edit_count"] == 2
    assert "-    return 'hello'" in res["diff"]
    assert "+    return 'hi'" in res["diff"]
    after_bytes = (root / "src" / "main.py").read_bytes()
    assert after_bytes == b"def greet():\r\n    return 'hi'\r\n\r\ndef bye():\r\n    return 'cya'\r\n"
    assert res["sha256"] == hashlib.sha256(after_bytes).hexdigest()

    rolled = io.rollback("ws-1", "local", 1, "op-edits-1", "run-edits", res["sha256"])
    assert rolled["action"] == "restored"
    assert (root / "src" / "main.py").read_bytes() == before_bytes


def test_workspace_io_patch_rejects_invalid_combinations_and_keeps_original(tmp_path):
    io, root = _setup_io(tmp_path)
    before = io.read("ws-1", "local", 1, "src/main.py")

    with pytest.raises(WorkspaceError) as both:
        io.patch(
            "ws-1", "local", 1,
            path="src/main.py", content="x", edits=[{"target": "a", "replacement": "b"}],
            expected_sha256=before["sha256"], operation_id="op-bad1", run_id="run-1",
        )
    assert both.value.code == "invalid_patch"

    with pytest.raises(WorkspaceError) as missing_sha:
        io.patch(
            "ws-1", "local", 1,
            path="src/main.py", edits=[{"target": "greet", "replacement": "hi"}],
            expected_sha256=None, operation_id="op-bad2", run_id="run-1",
        )
    assert missing_sha.value.code == "invalid_version"


def test_workspace_search_path_prefix_and_case_insensitive(tmp_path):
    io, _ = _setup_io(tmp_path)
    all_greet = io.search("ws-1", "local", 1, "greet", case_sensitive=False)
    assert [item["path"] for item in all_greet["matches"]] == ["docs/notes.md", "src/main.py"]

    docs_only = io.search("ws-1", "local", 1, "greet", path_prefix="docs", case_sensitive=False)
    assert [item["path"] for item in docs_only["matches"]] == ["docs/notes.md"]

    sensitive_empty = io.search("ws-1", "local", 1, "second line", path_prefix="docs", case_sensitive=True)
    assert sensitive_empty["matches"] == []
    insensitive = io.search("ws-1", "local", 1, "second line", path_prefix="docs", case_sensitive=False)
    assert len(insensitive["matches"]) == 1


def test_broker_http_surgical_patch_and_scoped_search_roundtrip(tmp_path):
    io, root = _setup_io(tmp_path)
    app = create_broker_app(io, instance_id="local", service_key="k" * 32)
    headers = {"Authorization": "Bearer " + ("k" * 32), "X-Omni-Instance": "local"}
    with TestClient(app, headers=headers) as client:
        before = client.post("/workspaces/ws-1/read", json={"policy_version": 1, "path": "src/dup.py"}).json()
        resp = client.post(
            "/workspaces/ws-1/patch",
            json={
                "policy_version": 1,
                "path": "src/dup.py",
                "edits": [{"target": "x = 1", "replacement": "x = 10", "replace_all": True}],
                "expected_sha256": before["sha256"],
                "operation_id": "op-http-edits",
                "run_id": "run-http",
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["edit_count"] == 1
        assert (root / "src" / "dup.py").read_text(encoding="utf-8") == "x = 10\nx = 10\ny = 2\n"

        scoped = client.post(
            "/workspaces/ws-1/search",
            json={"policy_version": 1, "query": "x = 10", "path_prefix": "src", "case_sensitive": True},
        )
        assert scoped.status_code == 200
        assert len(scoped.json()["matches"]) == 2


def test_tool_schemas_preserve_exact_legacy_serialization():
    digest = "a" * 64
    legacy_search = SearchArguments.model_validate({"query": "needle", "limit": 20}).model_dump(mode="json")
    assert legacy_search == {"query": "needle", "limit": 20}

    scoped_search = SearchArguments.model_validate(
        {"query": "needle", "path_prefix": "src", "case_sensitive": False}
    ).model_dump(mode="json")
    assert scoped_search == {"query": "needle", "limit": 50, "path_prefix": "src", "case_sensitive": False}

    with pytest.raises(ValidationError):
        SearchArguments.model_validate({"query": "x", "path_prefix": "../secrets"})

    legacy_patch = PatchArguments.model_validate(
        {"path": "a.py", "content": "ok", "expected_sha256": digest}
    ).model_dump(mode="json")
    assert legacy_patch == {"path": "a.py", "content": "ok", "expected_sha256": digest}

    legacy_v8_create = PatchArgumentsV8.model_validate({"path": "new.py", "content": "hi"}).model_dump(mode="json")
    assert legacy_v8_create == {"path": "new.py", "content": "hi", "expected_sha256": None}

    edits_patch = PatchArguments.model_validate(
        {"path": "a.py", "edits": [{"target": "old", "replacement": "new"}], "expected_sha256": digest}
    ).model_dump(mode="json")
    assert "content" not in edits_patch
    assert json.loads(json.dumps(edits_patch))["edits"][0]["target"] == "old"

    with pytest.raises(ValidationError):
        PatchArgumentsV8.model_validate({"path": "a.py", "edits": [{"target": "a", "replacement": "b"}]})
    with pytest.raises(ValidationError):
        PatchArguments.model_validate(
            {"path": "a.py", "content": "hi", "edits": [{"target": "a", "replacement": "b"}], "expected_sha256": digest}
        )
