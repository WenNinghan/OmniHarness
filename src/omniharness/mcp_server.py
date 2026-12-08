"""Expose OmniHarness's fail-closed workspace, calculator & verifier kernel as an MCP Server.

Allows IDEs and external agents (Cursor, Claude Code, Antigravity, etc.) to
consume OmniHarness's governed tools over standard MCP stdio transport:
- Always-on read-only & verification tools:
  ``workspace_outline``, ``workspace_list``, ``workspace_read``,
  ``workspace_search``, ``sandbox_calc``, ``verify_research_grounding``,
  ``verify_receipt``.
- Opt-in governed write tools (enabled ONLY with ``allow_write=True``):
  ``workspace_patch`` (SHA256 optimistic concurrency + surgical hunk edits),
  ``workspace_rollback`` (SHA256-verified safe rollback).
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from . import __version__
from .receipt import verify_run_receipt
from .sandbox_calc import run_isolated_calc
from .sdk import LocalWorkspaceGuard
from .verifiers import ResearchGroundingVerifier, VerifierPipeline
from .workspace_io import WorkspaceError


def _safe_workspace_call(fn, *args, **kwargs) -> dict[str, Any]:
    try:
        return fn(*args, **kwargs)
    except WorkspaceError as exc:
        return {"error": exc.code, "message": exc.message}
    except Exception as exc:
        return {"error": "MCP_TOOL_ERROR", "message": f"{type(exc).__name__}: {exc}"[:300]}


def create_omniharness_mcp_server(
    workspace_root: str | Path,
    *,
    allow_write: bool = False,
    write_allow: tuple[str, ...] = (".",),
    storage_root: str | Path | None = None,
) -> MCPServer:
    """Create a configured ``mcp.server.MCPServer`` bound to a single authorized workspace."""
    root = Path(workspace_root).resolve()
    if not root.is_dir():
        raise ValueError(f"Workspace directory does not exist: {root}")

    if storage_root is None:
        base_tmp = Path(__file__).resolve().parents[2] / ".omniharness" / "cache" / "tmp"
        if base_tmp.parent.parent.exists():
            base_tmp.mkdir(parents=True, exist_ok=True)
            resolved_storage = Path(tempfile.mkdtemp(prefix="omni-mcp-", dir=str(base_tmp)))
        else:
            resolved_storage = Path(tempfile.mkdtemp(prefix="omni-mcp-"))
    else:
        resolved_storage = Path(storage_root).resolve()

    guard = LocalWorkspaceGuard(
        root,
        storage_root=resolved_storage,
        write_allow=write_allow if allow_write else (),
        workspace_id="mcp-workspace",
        instance_id="mcp-server",
    )

    server = MCPServer(
        name="omniharness",
        title="OmniHarness Trustworthy Agent Kernel",
        version=__version__,
        instructions=(
            "OmniHarness fail-closed workspace and verification server. "
            "Secrets and symlinks are strictly excluded. Write operations require explicit opt-in "
            "and SHA256 optimistic concurrency."
        ),
    )

    @server.tool(
        name="workspace_outline",
        description="Extract a compact AST/structural symbol outline (classes, functions, exports) for workspace code files.",
    )
    def workspace_outline(path_prefix: str = ".", max_files: int = 60) -> str:
        return json.dumps(
            _safe_workspace_call(guard.outline, path_prefix=path_prefix, max_files=max_files),
            ensure_ascii=False,
        )

    @server.tool(
        name="workspace_list",
        description="List files and directories inside the authorized workspace (secrets and symlinks excluded).",
    )
    def workspace_list(path: str = ".") -> str:
        return json.dumps(_safe_workspace_call(guard.list, path), ensure_ascii=False)

    @server.tool(
        name="workspace_read",
        description="Read a UTF-8 file inside the authorized workspace and return its content plus SHA256.",
    )
    def workspace_read(path: str) -> str:
        return json.dumps(_safe_workspace_call(guard.read, path), ensure_ascii=False)

    @server.tool(
        name="workspace_search",
        description="Search literal text across authorized workspace files with optional path_prefix and case_sensitive.",
    )
    def workspace_search(
        query: str,
        limit: int = 50,
        path_prefix: str = ".",
        case_sensitive: bool = True,
    ) -> str:
        return json.dumps(
            _safe_workspace_call(
                guard.search,
                query,
                limit=limit,
                path_prefix=path_prefix,
                case_sensitive=case_sensitive,
            ),
            ensure_ascii=False,
        )

    @server.tool(
        name="sandbox_calc",
        description=(
            "Run deterministic exact arithmetic (Decimal, Fraction, statistics, datetime) "
            "inside a zero-network PEP 578 isolated Python subprocess."
        ),
    )
    def sandbox_calc(
        code: str,
        variables: dict[str, Any] | None = None,
        timeout_seconds: float = 5.0,
    ) -> str:
        return json.dumps(
            run_isolated_calc(code, variables=variables or {}, timeout_seconds=timeout_seconds),
            ensure_ascii=False,
        )

    @server.tool(
        name="verify_research_grounding",
        description=(
            "Deterministically verify structured research JSON for canonical statuses, "
            "document_id:line citation bounds, cutoff isolation, and UNVERIFIED numeric null rules."
        ),
    )
    async def verify_research_grounding(
        answer_json: dict[str, Any] | str,
        documents: list[dict[str, Any]] | dict[str, Any],
        cutoff: str | None = None,
        require_citations: bool = True,
    ) -> str:
        pipeline = VerifierPipeline([ResearchGroundingVerifier()], include_plugins=False)
        res = await pipeline.run(
            {"answer_json": answer_json, "documents": documents},
            {"cutoff": cutoff, "require_citations": require_citations},
        )
        return json.dumps(res, ensure_ascii=False)

    @server.tool(
        name="verify_receipt",
        description="Offline tamper-detection verification of an exported .omnirun.json execution receipt.",
    )
    def verify_receipt(receipt: dict[str, Any]) -> str:
        return json.dumps(verify_run_receipt(receipt), ensure_ascii=False)

    if allow_write:
        @server.tool(
            name="workspace_patch",
            description=(
                "Apply a SHA256-verified full content or surgical hunk edit to an authorized file. "
                "Refuses overwrites on version conflict."
            ),
        )
        def workspace_patch(
            path: str,
            expected_sha256: str | None = None,
            content: str | None = None,
            edits: list[dict[str, Any]] | None = None,
            operation_id: str | None = None,
        ) -> str:
            return json.dumps(
                _safe_workspace_call(
                    guard.patch,
                    path,
                    expected_sha256=expected_sha256,
                    content=content,
                    edits=edits,
                    operation_id=operation_id,
                ),
                ensure_ascii=False,
            )

        @server.tool(
            name="workspace_rollback",
            description="Safely roll back a previously applied workspace_patch if the file SHA256 has not drifted.",
        )
        def workspace_rollback(operation_id: str, expected_current_sha256: str) -> str:
            return json.dumps(
                _safe_workspace_call(
                    guard.rollback,
                    operation_id,
                    expected_current_sha256=expected_current_sha256,
                ),
                ensure_ascii=False,
            )

    return server
