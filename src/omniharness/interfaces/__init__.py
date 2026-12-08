"""OmniHarness Interfaces Domain: FastAPI app, CLI, embeddable SDK & MCP Server."""
from ..api import create_app
from ..cli import main as cli_main
from ..mcp_server import create_omniharness_mcp_server
from ..mcp_tools import MCPBoundaryError, MCPConfiguration, MCPRegistry
from ..sdk import (
    LocalWorkspaceGuard,
    calc_isolated,
    outline_workspace,
    verify_delivery,
    verify_receipt_file,
    verify_research_output,
)

__all__ = [
    "LocalWorkspaceGuard",
    "MCPBoundaryError",
    "MCPConfiguration",
    "MCPRegistry",
    "calc_isolated",
    "cli_main",
    "create_app",
    "create_omniharness_mcp_server",
    "outline_workspace",
    "verify_delivery",
    "verify_receipt_file",
    "verify_research_output",
]
