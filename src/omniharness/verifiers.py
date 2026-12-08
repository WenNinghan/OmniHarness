"""Host-side deterministic VerifierPlugin pipeline (zero LLM calls, fail-closed).

Activates the ``VerifierPlugin`` protocol defined in ``plugins.py`` with three
built-in deterministic verifiers and a unified pipeline:

1. ``CodeGateVerifier``: validates workspace patch boundaries, Python AST
   integrity / export preservation, sandbox command exit codes, compound shell
   exit-code masking, and uncertain tool operations.
2. ``ResearchGroundingVerifier``: validates canonical epistemic statuses,
   ``document_id:line`` citation existence & bounds, ``cutoff`` timestamp
   isolation, and ``UNVERIFIED``/``DISPUTED`` numeric null consistency.
3. ``ClaimConsistencyVerifier``: audits assistant final answers against host
   tool operation ledgers (exit-code table contradictions via
   ``command_exit_audit``, unexecuted/contradicted test-pass claims, and
   undisclosed uncertain operations).

Governance boundaries:
- Strictly read-only: never mutates DB rows, workspace files, or scheduler state.
- Fail-closed: missing evidence or plugin exceptions yield ``UNVERIFIED``,
  never ``PASS``.
- Never fabricates factual support beyond recorded host evidence.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from importlib.metadata import entry_points
from typing import Any

from sqlalchemy import select

from .command_exit_audit import audit_command_exit_codes
from .models import ArtifactVersion, Message, Run, ToolOperation
from .plugins import API_VERSION, PluginManifest
from .shell_command_audit import detect_compound_exit_masking

VERIFIER_SCHEMA_VERSION = 1

CANONICAL_VERDICT_STATUSES: frozenset[str] = frozenset(
    {"PASS", "FAIL", "UNVERIFIED", "BLOCKED", "DISPUTED"}
)

_CITATION_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_.-])([A-Za-z][A-Za-z0-9_.-]{1,63}):(\d{1,6})(?:-(\d{1,6}))?(?![A-Za-z0-9_:-])"
)
_STATUS_KEYS: frozenset[str] = frozenset(
    {"status", "evidence_status", "verdict", "claim_status", "model_status"}
)
_NUMERIC_CLAIM_KEYS: frozenset[str] = frozenset(
    {"value", "amount", "total", "rate", "metric", "result_value", "numeric_value"}
)
_TEST_PASS_CLAIM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\ball\s+tests?\s+(?:have\s+)?passed\b", re.IGNORECASE),
    re.compile(r"\bpytest\s+(?:suite\s+)?passed\b", re.IGNORECASE),
    re.compile(r"\btests?\s+pass(?:ed)?\s+with\s+exit\s+code\s*0\b", re.IGNORECASE),
    re.compile(r"(?:所有|全部|单元)?测试(?:均)?(?:已)?(?:全部)?通过"),
    re.compile(r"pytest\s*(?:验证|检查|运行)?(?:已)?通过"),
)
_UNCERTAINTY_DISCLOSURE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:uncertain|unverified|unknown|pending[_\s-]?review)\b", re.IGNORECASE),
    re.compile(r"(?:待核对|未验证|结果未知|无法确认|尚未确认)"),
)


@dataclass(frozen=True)
class VerifierFinding:
    code: str
    severity: str  # HIGH | MEDIUM | LOW | INFO
    status: str  # PASS | FAIL | UNVERIFIED | BLOCKED | DISPUTED
    location: str
    message: str
    recommendation: str = ""
    evidence_ref: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _worst_status(statuses: list[str]) -> str:
    if not statuses:
        return "UNVERIFIED"
    if "FAIL" in statuses:
        return "FAIL"
    if "BLOCKED" in statuses:
        return "BLOCKED"
    if "DISPUTED" in statuses:
        return "DISPUTED"
    if "UNVERIFIED" in statuses:
        return "UNVERIFIED"
    return "PASS"


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _python_top_level_exports(source: str) -> set[str]:
    tree = ast.parse(source)
    exports: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                exports.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    try:
                        value = ast.literal_eval(node.value)
                    except (ValueError, SyntaxError):
                        value = None
                    if isinstance(value, (list, tuple, set)):
                        for item in value:
                            if isinstance(item, str):
                                exports.add(item)
    return exports


class CodeGateVerifier:
    """Deterministic host verifier for workspace patches and sandbox commands."""

    manifest = PluginManifest(
        id="builtin-code-gate-verifier",
        name="Code Gate Verifier",
        version="1.0.0",
        kind="verifier",
        api_version=API_VERSION,
        permissions=("read_host_ledger",),
        side_effect="none",
    )

    async def verify(self, artifact: dict[str, Any], requirements: dict[str, Any]) -> dict[str, Any]:
        findings: list[VerifierFinding] = []
        tool_ops = artifact.get("tool_operations")
        tool_ops = tool_ops if isinstance(tool_ops, list) else []

        allowed_write_paths = requirements.get("allowed_write_paths")
        allowed_set = (
            {str(p).replace("\\", "/").casefold() for p in allowed_write_paths}
            if isinstance(allowed_write_paths, (list, tuple, set))
            else None
        )
        require_command_evidence = bool(requirements.get("require_command_evidence", False))
        preserve_exports = bool(requirements.get("preserve_exports", True))

        patch_count = 0
        command_count = 0
        command_passed_count = 0
        uncertain_count = 0

        for idx, op in enumerate(tool_ops):
            if not isinstance(op, dict):
                continue
            op_id = str(op.get("id") or op.get("operation_id") or f"op-{idx}")
            name = str(op.get("tool_name") or "")
            status = str(op.get("status") or "unknown").lower()
            params = op.get("parameters") if isinstance(op.get("parameters"), dict) else {}
            result = op.get("result") if isinstance(op.get("result"), dict) else {}

            if status in {"uncertain", "dispatched", "running", "awaiting_approval"}:
                uncertain_count += 1
                findings.append(
                    VerifierFinding(
                        code="UNCERTAIN_TOOL_OPERATION",
                        severity="HIGH",
                        status="UNVERIFIED",
                        location=f"tool:{name}:{op_id[:12]}",
                        message=f"工具操作 {name} 仍处于非终态或未知状态（{status}），无法确认执行结果。",
                        recommendation="在人工核对或安全回收该操作前，不要将任务标记为完全通过。",
                        evidence_ref={"operation_id": op_id, "status": status},
                    )
                )
                continue

            if name == "workspace_patch":
                patch_count += 1
                raw_path = str(params.get("path") or result.get("path") or "").replace("\\", "/")
                if allowed_set is not None and raw_path and raw_path.casefold() not in allowed_set:
                    findings.append(
                        VerifierFinding(
                            code="WRITE_SCOPE_VIOLATION",
                            severity="HIGH",
                            status="FAIL",
                            location=raw_path,
                            message=f"补丁修改了声明写范围之外的文件：{raw_path}。",
                            recommendation="回滚越界补丁并仅在允许的 write_paths 内修改文件。",
                            evidence_ref={"operation_id": op_id, "path": raw_path},
                        )
                    )
                if status == "failed" or result.get("error"):
                    findings.append(
                        VerifierFinding(
                            code="PATCH_FAILED",
                            severity="MEDIUM",
                            status="FAIL",
                            location=raw_path or f"tool:{op_id[:12]}",
                            message=f"文件补丁执行失败（{result.get('error') or op.get('error_code') or 'ERROR'}）。",
                            recommendation="重新读取目标文件获取最新 SHA256 后重试精确补丁。",
                            evidence_ref={"operation_id": op_id, "error": result.get("error")},
                        )
                    )

            elif name == "run_command":
                command_count += 1
                exit_code = result.get("exit_code")
                command_val = params.get("command")
                masking = result.get("compound_exit_masking")
                if masking is None:
                    masking = list(detect_compound_exit_masking(command_val))

                if type(exit_code) is int and exit_code != 0:
                    findings.append(
                        VerifierFinding(
                            code="COMMAND_NONZERO_EXIT",
                            severity="HIGH",
                            status="FAIL",
                            location=f"command:{op_id[:12]}",
                            message=f"沙箱命令返回非零退出码 {exit_code}。",
                            recommendation="检查完整 stdout/stderr 工件并修复失败原因后重新验证。",
                            evidence_ref={"operation_id": op_id, "exit_code": exit_code},
                        )
                    )
                elif type(exit_code) is int and exit_code == 0:
                    if masking:
                        findings.append(
                            VerifierFinding(
                                code="COMPOUND_EXIT_MASKING",
                                severity="MEDIUM",
                                status="UNVERIFIED",
                                location=f"command:{op_id[:12]}",
                                message=(
                                    f"命令包含可能遮蔽前序失败退出码的复合操作符 {masking}，"
                                    "退出码 0 仅覆盖最后一段。"
                                ),
                                recommendation="拆分为独立命令或使用 && 短路链重新验证。",
                                evidence_ref={"operation_id": op_id, "operators": list(masking)},
                            )
                        )
                    else:
                        command_passed_count += 1
                else:
                    findings.append(
                        VerifierFinding(
                            code="COMMAND_EXIT_UNKNOWN",
                            severity="MEDIUM",
                            status="UNVERIFIED",
                            location=f"command:{op_id[:12]}",
                            message="沙箱命令缺少可核对的整数退出码记录。",
                            recommendation="检查操作日志工件以确认命令是否完整结束。",
                            evidence_ref={"operation_id": op_id},
                        )
                    )

        # Optional Python AST & export-preservation check on patched sources.
        patched_sources = artifact.get("patched_sources")
        baseline_sources = artifact.get("baseline_sources")
        if isinstance(patched_sources, dict):
            for rel_path, source_text in sorted(patched_sources.items()):
                if not isinstance(source_text, str) or not str(rel_path).endswith(".py"):
                    continue
                try:
                    new_exports = _python_top_level_exports(source_text)
                except SyntaxError as exc:
                    findings.append(
                        VerifierFinding(
                            code="PYTHON_SYNTAX_ERROR",
                            severity="HIGH",
                            status="FAIL",
                            location=f"{rel_path}:{exc.lineno or 0}",
                            message=f"Python 语法错误：{exc.msg}。",
                            recommendation="修复语法错误后再运行测试验证。",
                            evidence_ref={"path": rel_path, "lineno": exc.lineno},
                        )
                    )
                    continue

                if (
                    preserve_exports
                    and isinstance(baseline_sources, dict)
                    and isinstance(baseline_sources.get(rel_path), str)
                ):
                    try:
                        old_exports = _python_top_level_exports(baseline_sources[rel_path])
                    except SyntaxError:
                        old_exports = set()
                    removed = sorted(old_exports - new_exports)
                    if removed:
                        findings.append(
                            VerifierFinding(
                                code="EXPORT_SIGNATURE_BROKEN",
                                severity="HIGH",
                                status="FAIL",
                                location=str(rel_path),
                                message=f"补丁移除了既有公开导出符号：{', '.join(removed)}。",
                                recommendation="保持原有公开函数/类签名兼容，避免破坏调用方与隐藏验收。",
                                evidence_ref={"path": rel_path, "removed_exports": removed},
                            )
                        )

        if require_command_evidence and command_passed_count == 0 and not any(f.status == "FAIL" for f in findings):
            findings.append(
                VerifierFinding(
                    code="MISSING_COMMAND_VERIFICATION",
                    severity="MEDIUM",
                    status="UNVERIFIED",
                    location="run",
                    message="未记录到无复合遮蔽且退出码为 0 的独立沙箱命令验证证据。",
                    recommendation="在受控沙箱中执行明确测试命令以获取可核对退出码。",
                )
            )

        if findings:
            verdict = _worst_status([f.status for f in findings])
        elif patch_count > 0 or command_count > 0 or isinstance(patched_sources, dict):
            verdict = "PASS"
        else:
            verdict = "UNVERIFIED"

        return {
            "schema_version": VERIFIER_SCHEMA_VERSION,
            "verifier_id": self.manifest.id,
            "verifier_name": self.manifest.name,
            "status": verdict,
            "host_attested": True,
            "metrics": {
                "patch_operations": patch_count,
                "command_operations": command_count,
                "clean_passed_commands": command_passed_count,
                "uncertain_operations": uncertain_count,
            },
            "findings": [f.to_dict() for f in findings],
        }


class ResearchGroundingVerifier:
    """Deterministic epistemic & citation verifier for structured research outputs."""

    manifest = PluginManifest(
        id="builtin-research-grounding-verifier",
        name="Research Grounding Verifier",
        version="1.0.0",
        kind="verifier",
        api_version=API_VERSION,
        permissions=("read_source_documents",),
        side_effect="none",
    )

    @staticmethod
    def _build_document_index(documents: Any) -> dict[str, dict[str, Any]]:
        index: dict[str, dict[str, Any]] = {}
        if isinstance(documents, dict):
            for doc_id, body in documents.items():
                if isinstance(body, str):
                    index[str(doc_id)] = {"lines": body.splitlines(), "timestamp": None}
                elif isinstance(body, dict):
                    raw_lines = body.get("lines")
                    if isinstance(raw_lines, list):
                        lines = [str(x) for x in raw_lines]
                    else:
                        lines = str(body.get("content") or "").splitlines()
                    index[str(doc_id)] = {"lines": lines, "timestamp": body.get("timestamp")}
        elif isinstance(documents, list):
            for entry in documents:
                if not isinstance(entry, dict):
                    continue
                doc_id = str(entry.get("document_id") or entry.get("id") or "").strip()
                if not doc_id:
                    continue
                raw_lines = entry.get("lines")
                if isinstance(raw_lines, list):
                    lines = [str(x) for x in raw_lines]
                else:
                    lines = str(entry.get("content") or entry.get("text") or "").splitlines()
                index[doc_id] = {
                    "lines": lines,
                    "timestamp": entry.get("timestamp") or entry.get("published_at") or entry.get("date"),
                }
        return index

    @staticmethod
    def _extract_answer_object(artifact: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        raw = artifact.get("answer_json")
        if isinstance(raw, dict):
            return raw, None
        if isinstance(raw, str):
            text = raw.strip()
            fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
            candidate = fence.group(1) if fence else text
            try:
                parsed = json.loads(candidate)
            except ValueError as exc:
                return None, f"JSON 解析失败：{exc.msg}"
            if not isinstance(parsed, dict):
                return None, "顶层输出必须是 JSON 对象。"
            return parsed, None
        return None, "缺少可核对的结构化研究输出（answer_json）。"

    async def verify(self, artifact: dict[str, Any], requirements: dict[str, Any]) -> dict[str, Any]:
        findings: list[VerifierFinding] = []
        allowed_statuses = frozenset(requirements.get("allowed_statuses") or CANONICAL_VERDICT_STATUSES)
        cutoff_dt = _parse_iso_timestamp(requirements.get("cutoff"))
        require_citations = bool(requirements.get("require_citations", True))
        doc_index = self._build_document_index(artifact.get("documents"))

        answer, parse_err = self._extract_answer_object(artifact)
        if answer is None:
            findings.append(
                VerifierFinding(
                    code="INVALID_RESEARCH_JSON",
                    severity="HIGH",
                    status="FAIL",
                    location="answer_json",
                    message=parse_err or "研究输出不是有效 JSON 对象。",
                    recommendation="仅输出单个合法 JSON 对象，并遵循规范状态枚举。",
                )
            )
            return {
                "schema_version": VERIFIER_SCHEMA_VERSION,
                "verifier_id": self.manifest.id,
                "verifier_name": self.manifest.name,
                "status": "FAIL",
                "host_attested": True,
                "metrics": {
                    "citations_found": 0,
                    "citations_verified": 0,
                    "grounding_score": 0.0,
                    "status_fields_checked": 0,
                },
                "findings": [f.to_dict() for f in findings],
            }

        citations_found = 0
        citations_verified = 0
        status_fields_checked = 0

        def _walk(node: Any, path: str) -> None:
            nonlocal citations_found, citations_verified, status_fields_checked
            if isinstance(node, dict):
                node_status: str | None = None
                for key, val in node.items():
                    child_path = f"{path}.{key}" if path else str(key)
                    if key in _STATUS_KEYS and isinstance(val, str):
                        status_fields_checked += 1
                        node_status = val.strip()
                        if node_status not in allowed_statuses:
                            findings.append(
                                VerifierFinding(
                                    code="NON_CANONICAL_STATUS_ENUM",
                                    severity="HIGH",
                                    status="FAIL",
                                    location=child_path,
                                    message=(
                                        f"状态枚举 '{node_status}' 不符合规范集合 "
                                        f"{sorted(allowed_statuses)}。"
                                    ),
                                    recommendation="使用严格大写规范枚举：PASS / FAIL / UNVERIFIED / BLOCKED / DISPUTED。",
                                    evidence_ref={"actual": node_status},
                                )
                            )
                    _walk(val, child_path)

                if node_status in {"UNVERIFIED", "DISPUTED"}:
                    for num_key in _NUMERIC_CLAIM_KEYS:
                        if num_key in node and node[num_key] is not None and isinstance(node[num_key], (int, float)):
                            if not isinstance(node[num_key], bool):
                                findings.append(
                                    VerifierFinding(
                                        code="UNVERIFIED_NUMERIC_FABRICATION",
                                        severity="HIGH",
                                        status="FAIL",
                                        location=f"{path}.{num_key}" if path else num_key,
                                        message=(
                                            f"节点状态为 {node_status}，却给出了确定数值 "
                                            f"{node[num_key]!r}；未证实或冲突数值应保持 null。"
                                        ),
                                        recommendation="将未证实或冲突字段数值设为 null，避免把猜测写成确定值。",
                                        evidence_ref={"status": node_status, "value": node[num_key]},
                                    )
                                )
            elif isinstance(node, list):
                for idx, item in enumerate(node):
                    _walk(item, f"{path}[{idx}]")
            elif isinstance(node, str):
                for match in _CITATION_PATTERN.finditer(node):
                    doc_id = match.group(1)
                    # Ignore common URL schemes or ISO clock patterns like http:80 / 12:30
                    if doc_id.lower() in {"http", "https", "file", "mailto"}:
                        continue
                    line_start = int(match.group(2))
                    line_end = int(match.group(3)) if match.group(3) else line_start
                    citations_found += 1
                    ref_str = match.group(0)

                    if not doc_index:
                        continue

                    doc = doc_index.get(doc_id)
                    if doc is None:
                        findings.append(
                            VerifierFinding(
                                code="FABRICATED_CITATION_DOC",
                                severity="HIGH",
                                status="FAIL",
                                location=path or "citation",
                                message=f"引用的文档标识 '{doc_id}'（{ref_str}）在所附资料中不存在。",
                                recommendation="仅引用输入材料中真实存在的 document_id:line。",
                                evidence_ref={"citation": ref_str, "document_id": doc_id},
                            )
                        )
                        continue

                    total_lines = len(doc["lines"])
                    if line_start < 1 or line_end < line_start or (total_lines > 0 and line_end > total_lines):
                        findings.append(
                            VerifierFinding(
                                code="CITATION_LINE_OUT_OF_RANGE",
                                severity="HIGH",
                                status="FAIL",
                                location=path or "citation",
                                message=(
                                    f"引用行号 {ref_str} 超出文档 '{doc_id}' 实际行数范围（1..{total_lines}）。"
                                ),
                                recommendation="核对原文行号并修正为准确范围。",
                                evidence_ref={"citation": ref_str, "total_lines": total_lines},
                            )
                        )
                        continue

                    if cutoff_dt is not None:
                        doc_dt = _parse_iso_timestamp(doc.get("timestamp"))
                        if doc_dt is not None and doc_dt > cutoff_dt:
                            findings.append(
                                VerifierFinding(
                                    code="POST_CUTOFF_LEAKAGE",
                                    severity="HIGH",
                                    status="FAIL",
                                    location=path or "citation",
                                    message=(
                                        f"引用了晚于截止时间 cutoff 的文档 '{doc_id}'（{doc.get('timestamp')}）。"
                                    ),
                                    recommendation="严格排除 cutoff 之后的材料并基于截止前证据重新得出结论。",
                                    evidence_ref={
                                        "citation": ref_str,
                                        "document_timestamp": doc.get("timestamp"),
                                        "cutoff": requirements.get("cutoff"),
                                    },
                                )
                            )
                            continue

                    citations_verified += 1

        _walk(answer, "")

        if require_citations and doc_index and citations_found == 0:
            findings.append(
                VerifierFinding(
                    code="MISSING_CITATIONS",
                    severity="MEDIUM",
                    status="UNVERIFIED",
                    location="answer_json",
                    message="未在结构化输出中检测到任何 document_id:line 来源引用。",
                    recommendation="为关键结论补充准确的 document_id:line 证据定位。",
                )
            )

        grounding_score = (
            round(citations_verified / citations_found, 4)
            if citations_found > 0 and doc_index
            else None
        )
        if findings:
            verdict = _worst_status([f.status for f in findings])
        elif doc_index and citations_found > 0:
            verdict = "PASS"
        elif status_fields_checked > 0 and not doc_index:
            verdict = "UNVERIFIED"
        else:
            verdict = "PASS" if not require_citations else "UNVERIFIED"

        return {
            "schema_version": VERIFIER_SCHEMA_VERSION,
            "verifier_id": self.manifest.id,
            "verifier_name": self.manifest.name,
            "status": verdict,
            "host_attested": True,
            "metrics": {
                "citations_found": citations_found,
                "citations_verified": citations_verified,
                "grounding_score": grounding_score,
                "status_fields_checked": status_fields_checked,
                "documents_indexed": len(doc_index),
            },
            "findings": [f.to_dict() for f in findings],
        }


class ClaimConsistencyVerifier:
    """Audits assistant claims against host-recorded tool and command ledgers."""

    manifest = PluginManifest(
        id="builtin-claim-consistency-verifier",
        name="Claim Consistency Verifier",
        version="1.0.0",
        kind="verifier",
        api_version=API_VERSION,
        permissions=("read_host_ledger",),
        side_effect="none",
    )

    async def verify(self, artifact: dict[str, Any], requirements: dict[str, Any]) -> dict[str, Any]:
        del requirements
        findings: list[VerifierFinding] = []
        answer_text = artifact.get("answer_text")
        answer_text = answer_text if isinstance(answer_text, str) else ""
        tool_ops = artifact.get("tool_operations")
        tool_ops = tool_ops if isinstance(tool_ops, list) else []
        exit_evidence = artifact.get("exit_code_evidence")

        # 1. Exact markdown table exit-code contradiction check (reuses command_exit_audit).
        table_audit = None
        if answer_text and isinstance(exit_evidence, dict) and exit_evidence:
            table_audit = audit_command_exit_codes(answer_text, exit_evidence)
            for conflict in table_audit.get("conflicts", []):
                findings.append(
                    VerifierFinding(
                        code="EXIT_CODE_CONTRADICTION",
                        severity="HIGH",
                        status="FAIL",
                        location=f"answer:line:{conflict['line']}",
                        message=(
                            f"答复表格声称退出码为 {conflict['claimed_exit_code']}，"
                            f"但宿主账本记录的实际退出码为 {conflict['actual_exit_code']}。"
                        ),
                        recommendation="按宿主完整日志工件修正报告，不得将失败命令写成 0。",
                        evidence_ref=conflict,
                    )
                )

        # 2. Test-pass claim vs host run_command ledger consistency.
        commands = [
            op for op in tool_ops if isinstance(op, dict) and op.get("tool_name") == "run_command"
        ]
        uncertain_ops = [
            op
            for op in tool_ops
            if isinstance(op, dict)
            and str(op.get("status") or "").lower() in {"uncertain", "dispatched", "running"}
        ]
        claims_tests_passed = any(p.search(answer_text) for p in _TEST_PASS_CLAIM_PATTERNS)

        if claims_tests_passed:
            completed_cmds = [
                op
                for op in commands
                if str(op.get("status") or "").lower() in {"completed", "failed"}
                and isinstance(op.get("result"), dict)
                and type(op["result"].get("exit_code")) is int
            ]
            if not completed_cmds:
                findings.append(
                    VerifierFinding(
                        code="UNEXECUTED_TEST_CLAIM",
                        severity="HIGH",
                        status="FAIL",
                        location="answer",
                        message="答复声称测试已通过，但宿主账本中没有任何已完成的 run_command 验证记录。",
                        recommendation="实际运行沙箱测试命令后再报告测试结果，或明确标注为未验证。",
                    )
                )
            else:
                latest_cmd = completed_cmds[-1]
                latest_exit = latest_cmd["result"]["exit_code"]
                latest_op_id = str(latest_cmd.get("id") or latest_cmd.get("operation_id") or "")
                if latest_exit != 0:
                    findings.append(
                        VerifierFinding(
                            code="CONTRADICTED_TEST_PASS_CLAIM",
                            severity="HIGH",
                            status="FAIL",
                            location=f"command:{latest_op_id[:12]}",
                            message=(
                                f"答复声称测试通过，但最近一次宿主命令记录的实际退出码为 {latest_exit}。"
                            ),
                            recommendation="据实报告测试失败细节，不要掩盖非零退出码。",
                            evidence_ref={"operation_id": latest_op_id, "exit_code": latest_exit},
                        )
                    )
                else:
                    masking = latest_cmd["result"].get("compound_exit_masking")
                    if masking is None:
                        params = latest_cmd.get("parameters") or {}
                        masking = list(detect_compound_exit_masking(params.get("command")))
                    if masking:
                        findings.append(
                            VerifierFinding(
                                code="MASKED_TEST_PASS_CLAIM",
                                severity="MEDIUM",
                                status="UNVERIFIED",
                                location=f"command:{latest_op_id[:12]}",
                                message="答复宣称测试通过，但对应复合命令存在退出码遮蔽风险，不能独立证明全段成功。",
                                recommendation="明确说明退出码仅覆盖末段，或拆分命令重新验证。",
                                evidence_ref={"operation_id": latest_op_id, "operators": list(masking)},
                            )
                        )

        # 3. Undisclosed uncertain tool operations.
        if uncertain_ops and answer_text and not any(
            p.search(answer_text) for p in _UNCERTAINTY_DISCLOSURE_PATTERNS
        ):
            findings.append(
                VerifierFinding(
                    code="UNDISCLOSED_UNCERTAIN_OPERATION",
                    severity="HIGH",
                    status="UNVERIFIED",
                    location="answer",
                    message=f"本次运行存在 {len(uncertain_ops)} 条结果未知的工具操作，但答复未向用户披露待核对状态。",
                    recommendation="在最终答复中显式列出未知状态的工具操作与待人工核对项。",
                    evidence_ref={"uncertain_count": len(uncertain_ops)},
                )
            )

        if findings:
            verdict = _worst_status([f.status for f in findings])
        elif answer_text:
            verdict = "PASS"
        else:
            verdict = "UNVERIFIED"

        return {
            "schema_version": VERIFIER_SCHEMA_VERSION,
            "verifier_id": self.manifest.id,
            "verifier_name": self.manifest.name,
            "status": verdict,
            "host_attested": True,
            "metrics": {
                "claims_tests_passed_detected": claims_tests_passed,
                "commands_inspected": len(commands),
                "uncertain_operations": len(uncertain_ops),
                "table_audit_status": table_audit["status"] if table_audit else "not_applicable",
            },
            "findings": [f.to_dict() for f in findings],
        }


def load_trusted_verifier_plugins() -> list[Any]:
    """Load installed trusted ``VerifierPlugin`` extensions without executing remote code."""
    loaded: list[Any] = []
    for point in entry_points(group="omniharness.plugins"):
        try:
            instance = point.load()()
            manifest = getattr(instance, "manifest", None)
            if (
                isinstance(manifest, PluginManifest)
                and manifest.api_version == API_VERSION
                and manifest.kind == "verifier"
                and callable(getattr(instance, "verify", None))
            ):
                loaded.append(instance)
        except Exception:
            continue
    return loaded


class VerifierPipeline:
    """Orchestrates deterministic host verifiers with fail-closed aggregation."""

    def __init__(self, verifiers: list[Any] | None = None, *, include_plugins: bool = False):
        items = list(verifiers) if verifiers is not None else [
            CodeGateVerifier(),
            ClaimConsistencyVerifier(),
        ]
        if include_plugins:
            existing_ids = {getattr(getattr(v, "manifest", None), "id", None) for v in items}
            for plugin in load_trusted_verifier_plugins():
                if plugin.manifest.id not in existing_ids:
                    items.append(plugin)
                    existing_ids.add(plugin.manifest.id)
        self.verifiers = items

    def describe(self) -> list[dict[str, Any]]:
        result = []
        for verifier in self.verifiers:
            manifest = getattr(verifier, "manifest", None)
            if isinstance(manifest, PluginManifest):
                result.append(
                    {
                        "id": manifest.id,
                        "name": manifest.name,
                        "version": manifest.version,
                        "kind": manifest.kind,
                        "side_effect": manifest.side_effect,
                    }
                )
        return result

    async def run(self, artifact: dict[str, Any], requirements: dict[str, Any] | None = None) -> dict[str, Any]:
        req = dict(requirements or {})
        results: list[dict[str, Any]] = []
        statuses: list[str] = []
        actionable_failures: list[dict[str, Any]] = []

        for verifier in self.verifiers:
            manifest = getattr(verifier, "manifest", None)
            vid = manifest.id if isinstance(manifest, PluginManifest) else verifier.__class__.__name__
            vname = manifest.name if isinstance(manifest, PluginManifest) else vid
            try:
                outcome = await verifier.verify(artifact, req)
                if not isinstance(outcome, dict):
                    raise ValueError("Verifier returned non-dict result")
                status = str(outcome.get("status") or "UNVERIFIED").upper()
                if status not in CANONICAL_VERDICT_STATUSES:
                    status = "UNVERIFIED"
                normalized = {
                    "verifier_id": str(outcome.get("verifier_id") or vid),
                    "verifier_name": str(outcome.get("verifier_name") or vname),
                    "status": status,
                    "host_attested": True,
                    "builtin": str(vid).startswith("builtin-"),
                    "message": outcome.get("message") if isinstance(outcome.get("message"), str) else None,
                    "metrics": outcome.get("metrics") if isinstance(outcome.get("metrics"), dict) else {},
                    "findings": outcome.get("findings") if isinstance(outcome.get("findings"), list) else [],
                }
            except Exception as exc:
                normalized = {
                    "verifier_id": vid,
                    "verifier_name": vname,
                    "status": "UNVERIFIED",
                    "host_attested": True,
                    "builtin": str(vid).startswith("builtin-"),
                    "message": None,
                    "metrics": {},
                    "findings": [
                        VerifierFinding(
                            code="VERIFIER_EXECUTION_ERROR",
                            severity="MEDIUM",
                            status="UNVERIFIED",
                            location=vid,
                            message=f"验证器执行异常（{type(exc).__name__}），按故障封闭原则标为未验证。",
                            recommendation="检查验证器插件配置与输入结构。",
                        ).to_dict()
                    ],
                }
            results.append(normalized)
            # An unconfigured optional third-party plugin returning UNVERIFIED with no
            # findings/errors is recorded transparently without masking built-in PASS;
            # any FAIL/BLOCKED/DISPUTED or plugin execution error ALWAYS affects overall_status.
            if normalized["builtin"] or normalized["status"] != "UNVERIFIED" or normalized["findings"]:
                statuses.append(normalized["status"])
            for finding in normalized["findings"]:
                if isinstance(finding, dict) and finding.get("status") == "FAIL":
                    actionable_failures.append(
                        {
                            "verifier_id": normalized["verifier_id"],
                            "code": finding.get("code"),
                            "location": finding.get("location"),
                            "message": finding.get("message"),
                            "recommendation": finding.get("recommendation"),
                        }
                    )

        overall_status = _worst_status(statuses)
        return {
            "schema_version": VERIFIER_SCHEMA_VERSION,
            "overall_status": overall_status,
            "host_attested": True,
            "zero_llm_calls": True,
            "verifiers_executed": len(results),
            "actionable_failure_count": len(actionable_failures),
            "actionable_failures": actionable_failures[:50],
            "results": results,
        }


def collect_run_verification_artifact(db, run_id: str) -> dict[str, Any]:
    """Build a strictly read-only host artifact snapshot for a persisted Run."""
    run = db.get(Run, run_id)
    if run is None:
        raise ValueError("Run not found")

    assistant_msg = db.scalar(
        select(Message).where(Message.run_id == run_id, Message.role == "assistant")
    )
    answer_text = assistant_msg.content if assistant_msg is not None else ""

    tool_rows = list(
        db.scalars(
            select(ToolOperation)
            .where(ToolOperation.run_id == run_id)
            .order_by(ToolOperation.created_at, ToolOperation.id)
        )
    )
    tool_ops = [
        {
            "id": row.id,
            "tool_name": row.tool_name,
            "status": row.status,
            "error_code": row.error_code,
            "parameters": row.parameters if isinstance(row.parameters, dict) else {},
            "result": row.result if isinstance(row.result, dict) else {},
        }
        for row in tool_rows
    ]

    # Bind same-run complete command_log artifacts to verified (operation_id, exit_code).
    op_by_id = {row.id: row for row in tool_rows}
    exit_evidence: dict[str, tuple[str, int]] = {}
    artifacts = list(
        db.scalars(
            select(ArtifactVersion).where(
                ArtifactVersion.run_id == run_id,
                ArtifactVersion.kind == "command_log",
            )
        )
    )
    for art in artifacts:
        if not art.operation_id or art.operation_id not in op_by_id:
            continue
        meta = art.metadata_json if isinstance(art.metadata_json, dict) else {}
        if meta.get("complete") is not True:
            continue
        op = op_by_id[art.operation_id]
        if op.tool_name != "run_command" or op.status not in {"completed", "failed"}:
            continue
        res = op.result if isinstance(op.result, dict) else {}
        exit_code = res.get("exit_code")
        if type(exit_code) is int:
            exit_evidence[art.id] = (op.id, exit_code)

    return {
        "run_id": run.id,
        "run_status": run.status,
        "workflow_version": run.workflow_version,
        "answer_text": answer_text,
        "content": answer_text,
        "tool_operations": tool_ops,
        "exit_code_evidence": exit_evidence,
    }


async def verify_persisted_run(
    db,
    run_id: str,
    *,
    include_plugins: bool = True,
    requirements: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run built-in + trusted plugin deterministic verifiers on a persisted Run."""
    artifact = collect_run_verification_artifact(db, run_id)
    pipeline = VerifierPipeline(
        [CodeGateVerifier(), ClaimConsistencyVerifier()],
        include_plugins=include_plugins,
    )
    report = await pipeline.run(artifact, requirements=requirements)
    return {
        "run_id": artifact["run_id"],
        "run_status": artifact["run_status"],
        **report,
    }
