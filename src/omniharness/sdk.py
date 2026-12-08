"""Embeddable Python SDK for OmniHarness's fail-closed workspace & verification kernel.

Allows engineers, CI pipelines, and researchers to embed OmniHarness's
governed workspace IO, AST outline, isolated calculator, deterministic
verifiers, and offline receipt verification in a few lines of Python.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from .receipt import verify_run_receipt
from .sandbox_calc import run_isolated_calc
from .verifiers import (
    ClaimConsistencyVerifier,
    CodeGateVerifier,
    ResearchGroundingVerifier,
    VerifierPipeline,
)
from .workspace_io import DictWorkspaceRegistry, WorkspaceGrant, WorkspaceIO
from .workspace_outline import outline_directory


class LocalWorkspaceGuard:
    """Governed local workspace facade backed by ``WorkspaceIO`` with SHA-verified patches & rollback."""

    def __init__(
        self,
        root: str | Path,
        *,
        storage_root: str | Path,
        write_allow: tuple[str, ...] = (),
        excludes: tuple[str, ...] = (),
        workspace_id: str = "sdk-local",
        instance_id: str = "sdk",
    ):
        resolved_root = Path(root).resolve()
        resolved_storage = Path(storage_root).resolve()
        resolved_storage.mkdir(parents=True, exist_ok=True)
        self.workspace_id = workspace_id
        self.instance_id = instance_id
        self.policy_version = 1
        self.grant = WorkspaceGrant(
            workspace_id=workspace_id,
            instance_id=instance_id,
            root=str(resolved_root),
            version=1,
            read_allow=(".",),
            write_allow=tuple(write_allow),
            excludes=tuple(excludes),
            enabled=True,
        )
        self.registry = DictWorkspaceRegistry([self.grant])
        self.io = WorkspaceIO(
            self.registry,
            resolved_storage,
            protected_roots=(resolved_storage,),
            require_write_lease=lambda *_: None,
        )

    def list(self, path: str = ".") -> dict[str, Any]:
        return self.io.list(self.workspace_id, self.instance_id, self.policy_version, path)

    def read(self, path: str) -> dict[str, Any]:
        return self.io.read(self.workspace_id, self.instance_id, self.policy_version, path)

    def search(
        self,
        query: str,
        *,
        limit: int = 50,
        path_prefix: str = ".",
        case_sensitive: bool = True,
    ) -> dict[str, Any]:
        return self.io.search(
            self.workspace_id,
            self.instance_id,
            self.policy_version,
            query,
            limit,
            path_prefix=path_prefix,
            case_sensitive=case_sensitive,
        )

    def outline(self, *, path_prefix: str = ".", max_files: int = 80) -> dict[str, Any]:
        return self.io.outline(
            self.workspace_id,
            self.instance_id,
            self.policy_version,
            path_prefix=path_prefix,
            max_files=max_files,
        )

    def patch(
        self,
        path: str,
        *,
        expected_sha256: str | None,
        content: str | None = None,
        edits: list[dict[str, Any]] | None = None,
        operation_id: str | None = None,
        run_id: str = "sdk-run",
    ) -> dict[str, Any]:
        op_id = operation_id or f"op-{uuid.uuid4().hex[:16]}"
        return self.io.patch(
            self.workspace_id,
            self.instance_id,
            self.policy_version,
            path=path,
            content=content,
            edits=edits,
            expected_sha256=expected_sha256,
            operation_id=op_id,
            run_id=run_id,
        )

    def rollback(
        self,
        operation_id: str,
        *,
        expected_current_sha256: str,
        run_id: str = "sdk-run",
    ) -> dict[str, Any]:
        return self.io.rollback(
            self.workspace_id,
            self.instance_id,
            self.policy_version,
            operation_id=operation_id,
            run_id=run_id,
            expected_current_sha256=expected_current_sha256,
        )


def outline_workspace(
    root: str | Path,
    *,
    path_prefix: str = ".",
    max_files: int = 80,
) -> dict[str, Any]:
    """Generate a compact AST/structural code outline for a workspace."""
    return outline_directory(root, path_prefix=path_prefix, max_files=max_files)


def calc_isolated(
    code: str,
    *,
    variables: dict[str, Any] | None = None,
    timeout_seconds: float = 5.0,
) -> dict[str, Any]:
    """Run exact math/data verification inside OmniHarness's PEP 578 isolated calculator."""
    return run_isolated_calc(code, variables=variables, timeout_seconds=timeout_seconds)


def verify_receipt_file(
    receipt_path: str | Path,
    *,
    master_key_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load and offline-verify a ``.omnirun.json`` execution receipt file."""
    data = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
    key_bytes = Path(master_key_path).read_bytes().strip() if master_key_path else None
    return verify_run_receipt(data, master_key=key_bytes)


def verify_research_output(
    answer_json: dict[str, Any] | str,
    documents: list[dict[str, Any]] | dict[str, Any],
    *,
    cutoff: str | None = None,
    require_citations: bool = True,
) -> dict[str, Any]:
    """Run deterministic citation, cutoff, and epistemic consistency checks synchronously."""
    pipeline = VerifierPipeline([ResearchGroundingVerifier()], include_plugins=False)
    return asyncio.run(
        pipeline.run(
            {"answer_json": answer_json, "documents": documents},
            {"cutoff": cutoff, "require_citations": require_citations},
        )
    )


def verify_delivery(
    *,
    answer_text: str,
    tool_operations: list[dict[str, Any]],
    allowed_write_paths: list[str] | None = None,
    patched_sources: dict[str, str] | None = None,
    baseline_sources: dict[str, str] | None = None,
    exit_code_evidence: dict[str, tuple[str, int]] | None = None,
    require_command_evidence: bool = False,
) -> dict[str, Any]:
    """Run CodeGate + ClaimConsistency host verifiers synchronously."""
    pipeline = VerifierPipeline([CodeGateVerifier(), ClaimConsistencyVerifier()], include_plugins=False)
    return asyncio.run(
        pipeline.run(
            {
                "answer_text": answer_text,
                "tool_operations": tool_operations,
                "patched_sources": patched_sources,
                "baseline_sources": baseline_sources,
                "exit_code_evidence": exit_code_evidence or {},
            },
            {
                "allowed_write_paths": allowed_write_paths,
                "require_command_evidence": require_command_evidence,
            },
        )
    )


__all__ = [
    "LocalWorkspaceGuard",
    "calc_isolated",
    "outline_workspace",
    "verify_delivery",
    "verify_receipt_file",
    "verify_research_output",
    "verify_run_receipt",
]
