"""OmniHarness Verification Domain: deterministic VerifierPipeline, audits & receipts."""
from ..command_exit_audit import audit_command_exit_codes
from ..evidence_view import evidence_page
from ..plugins import API_VERSION, PluginManifest, VerifierPlugin, discover_plugins
from ..receipt import RECEIPT_SCHEMA, build_run_receipt, verify_run_receipt
from ..shell_command_audit import detect_compound_exit_masking
from ..verifiers import (
    ClaimConsistencyVerifier,
    CodeGateVerifier,
    ResearchGroundingVerifier,
    VerifierFinding,
    VerifierPipeline,
    verify_persisted_run,
)

__all__ = [
    "API_VERSION",
    "ClaimConsistencyVerifier",
    "CodeGateVerifier",
    "PluginManifest",
    "RECEIPT_SCHEMA",
    "ResearchGroundingVerifier",
    "VerifierFinding",
    "VerifierPipeline",
    "VerifierPlugin",
    "audit_command_exit_codes",
    "build_run_receipt",
    "detect_compound_exit_masking",
    "discover_plugins",
    "evidence_page",
    "verify_persisted_run",
    "verify_run_receipt",
]
