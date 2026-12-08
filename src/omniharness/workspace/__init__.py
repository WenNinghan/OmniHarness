"""OmniHarness Workspace Domain: physical-identity IO, broker, AST outline & safe rollback."""
from ..m4_rollback import RollbackPatchRequest, RollbackRunRequest, rollback_patch, rollback_run_patches
from ..m4_tools import EXTENDED_TOOL_NAMES, WorkspaceToolGateway, tool_definitions
from ..workspace_broker import create_broker_app
from ..workspace_client import BrokerClient
from ..workspace_io import (
    DictWorkspaceRegistry,
    NativeWorkspaceIO,
    WorkspaceError,
    WorkspaceGrant,
    WorkspaceIO,
)
from ..workspace_outline import (
    extract_file_outline,
    extract_python_symbols,
    extract_ts_symbols,
    outline_directory,
)

__all__ = [
    "BrokerClient",
    "DictWorkspaceRegistry",
    "EXTENDED_TOOL_NAMES",
    "NativeWorkspaceIO",
    "RollbackPatchRequest",
    "RollbackRunRequest",
    "WorkspaceError",
    "WorkspaceGrant",
    "WorkspaceIO",
    "WorkspaceToolGateway",
    "create_broker_app",
    "extract_file_outline",
    "extract_python_symbols",
    "extract_ts_symbols",
    "outline_directory",
    "rollback_patch",
    "rollback_run_patches",
    "tool_definitions",
]
