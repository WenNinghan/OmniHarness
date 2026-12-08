"""Leak-free paired ablation runner for Research (Split A/B) & Tier 2 Multi-File Repos.

Strict scientific & governance boundaries:
- Zero Holdout Split C contact: Research runs ONLY on Split A + Split B
  (research-001..research-007); Split C (research-008..010) is hard-blocked.
- Zero leakage: Hidden acceptance tests (`examples/evaluation/optimization-v1/*/hidden/`)
  and `tasks.json` expected/acceptance_criteria are NEVER exposed to any model or
  host verifier during execution or bounded revision.
- Zero fabricated billing: Uses only live server-persisted provider token counts;
  `cost_usd` remains `null`.
- Idempotent per-slot JSONL checkpointing on G-drive so partial runs resume cleanly.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omniharness.eval_candidate import build_candidate_prompt
from omniharness.eval_integrity import verify_eval_integrity
from omniharness.eval_scoring import (
    DATASET_SPLITS,
    TASK_TO_SPLIT,
    grade_research_task,
    load_regression_dataset,
)
from omniharness.harness_bench import _parse_omni_groups, discover_tier2_workspace_tasks
from omniharness.sandbox_calc import run_isolated_calc
from omniharness.sdk import LocalWorkspaceGuard
from omniharness.structured_json import extract_json_payload
from omniharness.verifiers import CodeGateVerifier, ResearchGroundingVerifier, VerifierPipeline
from omniharness.workspace_outline import outline_directory

ROOT = Path(__file__).resolve().parents[1]
TMP_BASE = ROOT / ".omniharness" / "cache" / "tmp"
OPTIMIZATION_V1_DIR = ROOT / "examples" / "evaluation" / "optimization-v1"

DEFAULT_FLASH_MODEL = "glm-5.3-flash"
DEFAULT_PRO_MODEL = "glm-5.4"
BASE_URL = "http://127.0.0.1:8787"


def _wilson_ci95(passed: int, total: int) -> dict[str, Any] | None:
    if total <= 0:
        return None
    z = 1.959963984540054
    p = passed / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
    return {"low": round(max(0.0, center - half), 4), "high": round(min(1.0, center + half), 4), "method": "wilson_95"}


class LiveOmniClient:
    """Thin loopback client for live local OmniHarness (local_auto, zero secrets read)."""

    def __init__(self, base_url: str = BASE_URL):
        self.base_url = base_url.rstrip("/")
        self.models_by_name = self._load_models()

    def _req(self, path: str, *, method: str = "GET", body: dict | None = None, timeout: float = 30.0) -> Any:
        headers: dict[str, str] = {}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if method != "GET":
            headers["X-Omni-Request"] = "1"
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else None

    def _load_models(self) -> dict[str, dict[str, Any]]:
        models = self._req("/api/v1/model-configs")
        result: dict[str, dict[str, Any]] = {}
        for m in models:
            if m.get("enabled"):
                result[str(m["model_name"])] = m
        return result

    def model_id(self, model_name: str) -> str:
        if model_name not in self.models_by_name:
            raise RuntimeError(f"Enabled model '{model_name}' not found on {self.base_url}")
        return str(self.models_by_name[model_name]["id"])

    def call_once(
        self,
        *,
        model_name: str,
        prompt: str,
        title: str,
        timeout_seconds: float = 135.0,
    ) -> dict[str, Any]:
        """Run one durable single-turn conversation on live 8787 and return answer + usage."""
        mid = self.model_id(model_name)
        t0 = time.monotonic()
        conv = self._req("/api/v1/conversations", method="POST", body={"title": title[:120]})
        conv_id = conv["id"]
        sent = self._req(
            f"/api/v1/conversations/{conv_id}/messages",
            method="POST",
            body={
                "content": prompt,
                "model_config_id": mid,
                "client_request_id": f"abl-{uuid.uuid4().hex[:16]}",
                "workflow_type": "chat",
            },
        )
        run_id = sent["run_id"]
        deadline = t0 + timeout_seconds
        run_data: dict[str, Any] = {}
        timed_out = False
        while True:
            run_data = self._req(f"/api/v1/runs/{run_id}")
            if run_data.get("status") in {"completed", "failed", "cancelled", "interrupted"}:
                break
            if time.monotonic() >= deadline:
                timed_out = True
                try:
                    self._req(f"/api/v1/runs/{run_id}/cancel", method="POST", body={})
                except Exception:
                    pass
                time.sleep(0.5)
                run_data = self._req(f"/api/v1/runs/{run_id}")
                break
            time.sleep(0.6)

        duration = round(time.monotonic() - t0, 3)
        messages = self._req(f"/api/v1/conversations/{conv_id}/messages")
        assistant_msgs = [m for m in messages if m.get("role") == "assistant"]
        answer_text = assistant_msgs[-1].get("content", "") if assistant_msgs else ""
        usage = run_data.get("usage") if isinstance(run_data.get("usage"), dict) else {}
        in_tok = usage.get("input_tokens") if type(usage.get("input_tokens")) is int else None
        out_tok = usage.get("output_tokens") if type(usage.get("output_tokens")) is int else None
        tot_tok = (in_tok + out_tok) if (in_tok is not None and out_tok is not None) else None
        return {
            "run_id": run_id,
            "model_name": model_name,
            "status": "timeout" if timed_out else str(run_data.get("status") or "unknown"),
            "error_code": run_data.get("error_code"),
            "answer_text": answer_text,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": tot_tok,
            "cost_usd": None,
            "duration_seconds": duration,
        }


# ---------------------------------------------------------------------------
# Experiment 1: Research Split A/B Verifier + Isolated Calc + Bounded Revise
# ---------------------------------------------------------------------------


def _public_docs_for_verifier(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract ONLY public source_documents from task['input'] (never expected/criteria)."""
    docs_out: list[dict[str, Any]] = []
    for doc in task["input"].get("source_documents", []):
        raw_lines = doc.get("lines", [])
        # Build 1-indexed line list matching line numbers in source_documents
        max_line = max((int(item.get("line", 0)) for item in raw_lines), default=0)
        lines = [""] * max_line
        for item in raw_lines:
            ln = int(item.get("line", 0))
            if 1 <= ln <= max_line:
                lines[ln - 1] = str(item.get("text", ""))
        docs_out.append(
            {
                "document_id": str(doc["document_id"]),
                "timestamp": doc.get("published_at"),
                "lines": lines,
            }
        )
    return docs_out


def _build_research_harness_draft_prompt(task: dict[str, Any]) -> str:
    base = build_candidate_prompt(task, profile="omniharness-rc1")
    return (
        base
        + "\n\n【宿主计算与核验协同指令（通用、与题无关）】\n"
        "- 若本题涉及多条数值相加、单位换算（如 Wh→kWh、MB→GB）、分母比例、去重统计或差值计算，请额外在顶层 JSON 中增加一个可选字段 `_calc_code`（纯 Python 单行或短脚本，使用 `Decimal` 把关键数值计算赋给 `result`），宿主会在无网络隔离沙箱中替你精确复算并核对所有引用与截止时间。\n"
        "- 若不涉及数值计算，可省略 `_calc_code`。\n"
        "- 请确保严格遵守资料中所有的单位要求、时间截止 cutoff 排除规则、同名主体区分、转载去重规则与缺失/冲突保持 null 的要求。"
    )


def _strip_helper_fields(raw_text: str) -> tuple[str, dict[str, Any] | None, str | None]:
    """Parse JSON object from model output, extract optional `_calc_code`, return clean JSON string."""
    try:
        extracted = extract_json_payload(raw_text)
        parsed = json.loads(extracted)
    except Exception:
        return raw_text, None, None
    if not isinstance(parsed, dict):
        return raw_text, None, None
    calc_code = parsed.pop("_calc_code", None)
    if not isinstance(calc_code, str) or not calc_code.strip():
        calc_code = None
    clean_text = json.dumps(parsed, ensure_ascii=False)
    return clean_text, parsed, calc_code


def _extract_numeric_values(obj: Any) -> list[float]:
    vals: list[float] = []
    if isinstance(obj, bool):
        return vals
    if isinstance(obj, (int, float)):
        vals.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            vals.extend(_extract_numeric_values(v))
    elif isinstance(obj, list):
        for item in obj:
            vals.extend(_extract_numeric_values(item))
    return vals


def _run_research_harness_arm(
    client: LiveOmniClient,
    task: dict[str, Any],
    *,
    flash_model: str,
    pro_model: str,
) -> dict[str, Any]:
    """Arm R3: Flash Draft + ResearchGroundingVerifier + sandbox_calc + Escalated Bounded Revise."""
    calls: list[dict[str, Any]] = []
    draft_prompt = _build_research_harness_draft_prompt(task)
    draft_call = client.call_once(
        model_name=flash_model,
        prompt=draft_prompt,
        title=f"abl-R3-draft-{task['id']}",
        timeout_seconds=100.0,
    )
    calls.append({"stage": "draft_flash", **draft_call})

    clean_json_text, parsed_obj, calc_code = _strip_helper_fields(draft_call["answer_text"])
    public_docs = _public_docs_for_verifier(task)
    cutoff = task["input"].get("cutoff")

    # 1. Host deterministic ResearchGroundingVerifier (zero LLM calls, zero expected access)
    pipeline = VerifierPipeline([ResearchGroundingVerifier()], include_plugins=False)
    verifier_report = asyncio.run(
        pipeline.run(
            {"answer_json": parsed_obj if parsed_obj is not None else clean_json_text, "documents": public_docs},
            {"cutoff": cutoff, "require_citations": True},
        )
    )

    # 2. Host isolated sandbox_calc verification if model supplied `_calc_code`
    calc_report: dict[str, Any] | None = None
    calc_mismatch = False
    if calc_code is not None:
        calc_report = run_isolated_calc(calc_code, timeout_seconds=5.0)
        if calc_report.get("ok") is not True:
            calc_mismatch = True
        elif parsed_obj is not None:
            # Check if scalar Decimal/numeric calc result appears inside answer numeric fields
            res_val = calc_report.get("result")
            try:
                num_res = float(res_val)
                nums_in_answer = _extract_numeric_values(parsed_obj)
                if nums_in_answer and not any(abs(n - num_res) <= 1e-6 for n in nums_in_answer):
                    calc_mismatch = True
            except (TypeError, ValueError):
                pass

    # 3. Deterministic Escalation Gate:
    # Always run 1 independent verification/revise pass when:
    # - ResearchGroundingVerifier flagged FAIL / UNVERIFIED, OR
    # - sandbox_calc failed or mismatched the draft JSON, OR
    # - draft failed/timed out or did not parse cleanly.
    # Additionally, for complex multi-doc synthesis with >2 documents when no calc_code was verified,
    # escalate to Thinking-Tier Pro for an independent cross-audit with host evidence!
    needs_revise = (
        verifier_report["overall_status"] != "PASS"
        or calc_mismatch
        or parsed_obj is None
        or draft_call["status"] != "completed"
        or (len(public_docs) >= 3 and calc_report is None)
    )

    final_text = clean_json_text
    escalated_to_pro = False
    revise_reason: list[str] = []
    if verifier_report["overall_status"] != "PASS":
        revise_reason.append(f"verifier_{verifier_report['overall_status']}")
    if calc_mismatch:
        revise_reason.append("sandbox_calc_mismatch_or_error")
    if parsed_obj is None:
        revise_reason.append("json_parse_error")
    if len(public_docs) >= 3 and calc_report is None:
        revise_reason.append("multi_doc_unverified_arithmetic_escalation")

    if needs_revise:
        escalated_to_pro = True
        findings_summary = json.dumps(
            {
                "verifier_overall_status": verifier_report["overall_status"],
                "verifier_findings": [
                    f for r in verifier_report["results"] for f in r.get("findings", [])
                ],
                "host_sandbox_calc": calc_report,
                "escalation_reasons": revise_reason,
            },
            ensure_ascii=False,
            indent=2,
        )
        revise_prompt = (
            build_candidate_prompt(task, profile="omniharness-rc1")
            + "\n\n【前置执行草稿与宿主确定性核验报告】\n"
            + "请严格核对以下草稿与宿主核验事实；修正所有引用、截止时间 cutoff、同名主体混淆、转载去重、分母/单位换算与状态枚举错误，直接输出修正后的最终单个 JSON 对象（不要包含 `_calc_code` 字段，不要输出任何额外解释）：\n\n"
            + f"执行层草稿：\n```json\n{clean_json_text[:6000]}\n```\n\n"
            + f"宿主确定性核验报告（零模型调用生成）：\n```json\n{findings_summary[:4000]}\n```"
        )
        revise_call = client.call_once(
            model_name=pro_model,
            prompt=revise_prompt,
            title=f"abl-R3-revise-{task['id']}",
            timeout_seconds=140.0,
        )
        calls.append({"stage": "revise_pro", **revise_call})
        rev_clean, rev_obj, _ = _strip_helper_fields(revise_call["answer_text"])
        if rev_obj is not None:
            final_text = rev_clean

    graded = grade_research_task(task, final_text)
    total_in = sum(c["input_tokens"] or 0 for c in calls)
    total_out = sum(c["output_tokens"] or 0 for c in calls)
    total_dur = round(sum(c["duration_seconds"] for c in calls), 3)
    return {
        "experiment": "research_ablation",
        "arm_id": f"omniharness_verified_escalate({flash_model}->{pro_model})",
        "task_id": task["id"],
        "split": TASK_TO_SPLIT[task["id"]],
        "passed": graded["passed"] is True,
        "checks_passed": sum(1 for c in graded.get("checks", []) if c.get("passed")),
        "checks_total": len(graded.get("checks", [])),
        "failed_checks": [c["name"] for c in graded.get("checks", []) if not c.get("passed")],
        "calls_count": len(calls),
        "escalated_to_pro": escalated_to_pro,
        "revise_reasons": revise_reason,
        "draft_verifier_status": verifier_report["overall_status"],
        "sandbox_calc_used": calc_report is not None,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "total_tokens": total_in + total_out,
        "cost_usd": None,
        "duration_seconds": total_dur,
        "run_ids": [c["run_id"] for c in calls],
    }


def run_research_experiment(
    client: LiveOmniClient,
    *,
    out_dir: Path,
    flash_model: str,
    pro_model: str,
) -> list[dict[str, Any]]:
    dataset, _sha = load_regression_dataset()
    allowed_ids = set(DATASET_SPLITS["A"]) | set(DATASET_SPLITS["B"])
    holdout_c_ids = set(DATASET_SPLITS["C"])
    research_tasks = [
        t for t in dataset["tasks"]
        if t.get("category") == "research" and t["id"] in allowed_ids and t["id"] not in holdout_c_ids
    ]
    assert len(research_tasks) == 7, f"Expected 7 Split A/B research tasks, got {len(research_tasks)}"
    assert all(TASK_TO_SPLIT[t["id"]] in {"A", "B"} for t in research_tasks)

    ckpt_file = out_dir / "research-ablation-attempts.jsonl"
    existing: dict[tuple[str, str], dict[str, Any]] = {}
    if ckpt_file.is_file():
        for line in ckpt_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                existing[(rec["arm_id"], rec["task_id"])] = rec

    def _save(rec: dict[str, Any]) -> None:
        existing[(rec["arm_id"], rec["task_id"])] = rec
        with ckpt_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    results: list[dict[str, Any]] = []
    for task in research_tasks:
        tid = task["id"]
        split = TASK_TO_SPLIT[tid]

        # Arm R1: Flash single-shot
        arm1 = f"{flash_model}::single_shot"
        if (arm1, tid) in existing:
            results.append(existing[(arm1, tid)])
        else:
            prompt = build_candidate_prompt(task, profile="omniharness-rc1")
            call = client.call_once(model_name=flash_model, prompt=prompt, title=f"abl-R1-{tid}", timeout_seconds=100.0)
            graded = grade_research_task(task, call["answer_text"])
            rec = {
                "experiment": "research_ablation",
                "arm_id": arm1,
                "task_id": tid,
                "split": split,
                "passed": graded["passed"] is True,
                "checks_passed": sum(1 for c in graded.get("checks", []) if c.get("passed")),
                "checks_total": len(graded.get("checks", [])),
                "failed_checks": [c["name"] for c in graded.get("checks", []) if not c.get("passed")],
                "calls_count": 1,
                "escalated_to_pro": False,
                "input_tokens": call["input_tokens"],
                "output_tokens": call["output_tokens"],
                "total_tokens": call["total_tokens"],
                "cost_usd": None,
                "duration_seconds": call["duration_seconds"],
                "run_ids": [call["run_id"]],
            }
            _save(rec)
            results.append(rec)
            print(f"[Research] {arm1} | {tid} ({split}) -> passed={rec['passed']} tok={rec['total_tokens']}", flush=True)

        # Arm R2: Pro single-shot
        arm2 = f"{pro_model}::single_shot"
        if (arm2, tid) in existing:
            results.append(existing[(arm2, tid)])
        else:
            prompt = build_candidate_prompt(task, profile="omniharness-rc1")
            call = client.call_once(model_name=pro_model, prompt=prompt, title=f"abl-R2-{tid}", timeout_seconds=140.0)
            graded = grade_research_task(task, call["answer_text"])
            rec = {
                "experiment": "research_ablation",
                "arm_id": arm2,
                "task_id": tid,
                "split": split,
                "passed": graded["passed"] is True,
                "checks_passed": sum(1 for c in graded.get("checks", []) if c.get("passed")),
                "checks_total": len(graded.get("checks", [])),
                "failed_checks": [c["name"] for c in graded.get("checks", []) if not c.get("passed")],
                "calls_count": 1,
                "escalated_to_pro": False,
                "input_tokens": call["input_tokens"],
                "output_tokens": call["output_tokens"],
                "total_tokens": call["total_tokens"],
                "cost_usd": None,
                "duration_seconds": call["duration_seconds"],
                "run_ids": [call["run_id"]],
            }
            _save(rec)
            results.append(rec)
            print(f"[Research] {arm2} | {tid} ({split}) -> passed={rec['passed']} tok={rec['total_tokens']}", flush=True)

        # Arm R3: OmniHarness Verifier + SandboxCalc + Escalated Bounded Revise
        arm3 = f"omniharness_verified_escalate({flash_model}->{pro_model})"
        if (arm3, tid) in existing:
            results.append(existing[(arm3, tid)])
        else:
            rec = _run_research_harness_arm(client, task, flash_model=flash_model, pro_model=pro_model)
            _save(rec)
            results.append(rec)
            print(
                f"[Research] {arm3} | {tid} ({split}) -> passed={rec['passed']} "
                f"esc={rec['escalated_to_pro']} calc={rec['sandbox_calc_used']} tok={rec['total_tokens']}",
                flush=True,
            )

    return results


# ---------------------------------------------------------------------------
# Experiment 2: Tier 2 Multi-File Repository Engineering Ablation (9 Repos)
# ---------------------------------------------------------------------------


def _editable_files_for_task(task_dir: Path) -> list[str]:
    """Return sorted relative code files inside workspace/ (excluding README, smoke, tsconfig)."""
    ws = task_dir / "workspace"
    excluded = {"README.md", "smoke.py", "smoke.ts", "tsconfig.json"}
    files = []
    for p in sorted(ws.rglob("*")):
        if p.is_file():
            rel = p.relative_to(ws).as_posix()
            if rel not in excluded:
                files.append(rel)
    return files


def _build_tier2_prompt(task_dir: Path, *, include_outline: bool) -> str:
    ws = task_dir / "workspace"
    readme = (ws / "README.md").read_text(encoding="utf-8")
    editable = _editable_files_for_task(task_dir)
    smoke_name = "smoke.ts" if (ws / "smoke.ts").is_file() else "smoke.py"
    smoke_text = (ws / smoke_name).read_text(encoding="utf-8")

    parts = [
        "你正在修复一个本地多文件代码仓库。请严格遵守所有规格、边界条件、异常类型和 CLI 退出码约定。",
        "",
        "## 任务说明（README.md）",
        readme.strip(),
        "",
        f"## 允许修改的文件列表（仅可修改这些文件）\n{json.dumps(editable, ensure_ascii=False)}",
    ]
    if include_outline:
        outline = outline_directory(ws, max_files=30)
        parts.append("\n## 宿主提取的 AST / 符号大纲（workspace_outline）")
        parts.append(json.dumps(outline["files"], ensure_ascii=False, indent=2))

    parts.append("\n## 当前工作区源码文件")
    for rel in editable:
        content = (ws / rel).read_text(encoding="utf-8")
        parts.append(f"### FILE: {rel}\n```\n{content}\n```")

    parts.append(f"\n## 公开冒烟脚本（只读参考，禁止修改：{smoke_name}）\n```\n{smoke_text}\n```")
    parts.append(
        "\n## 输出格式要求（极其重要）\n"
        '请只输出一个合法 JSON 对象：`{"files": {"相对路径": "修改后的完整文件源码", ...}}`。\n'
        "- 只包含需要修改的允许文件路径，不要包含 README.md / smoke.py / smoke.ts。\n"
        "- 不要在 JSON 外输出长篇解释，保持思维简洁防止输出截断。"
    )
    return "\n".join(parts)


def _extract_file_patch_map(raw_text: str, allowed_files: list[str]) -> tuple[dict[str, str] | None, str | None]:
    allowed_set = set(allowed_files)
    try:
        payload = extract_json_payload(raw_text)
        parsed = json.loads(payload)
    except Exception:
        # Fallback: try fenced JSON block search if extra prose wrapped it
        match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw_text, re.DOTALL | re.IGNORECASE)
        if not match:
            return None, "JSON_PARSE_FAILED"
        try:
            parsed = json.loads(match.group(1))
        except Exception:
            return None, "JSON_PARSE_FAILED"

    if not isinstance(parsed, dict):
        return None, "TOP_LEVEL_NOT_OBJECT"
    files_obj = parsed.get("files") if isinstance(parsed.get("files"), dict) else parsed
    if not isinstance(files_obj, dict) or not files_obj:
        return None, "EMPTY_FILES_MAP"

    out: dict[str, str] = {}
    for k, v in files_obj.items():
        norm = str(k).replace("\\", "/").lstrip("./")
        if norm not in allowed_set:
            return None, f"OUT_OF_SCOPE_FILE:{norm}"
        if not isinstance(v, str):
            return None, f"NON_STRING_CONTENT:{norm}"
        out[norm] = v
    if not out:
        return None, "EMPTY_FILES_MAP"
    return out, None


def _run_subprocess_in_copy(
    ws_copy: Path,
    *,
    script_name: str,
    language: str,
    task_tmp: Path,
    timeout_seconds: float = 25.0,
) -> dict[str, Any]:
    env: dict[str, str] = {
        "TEMP": str(task_tmp),
        "TMP": str(task_tmp),
        "TMPDIR": str(task_tmp),
        "PYTHONIOENCODING": "utf-8",
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT"):
            val = os.environ.get(key) or os.environ.get(key.title())
            if val:
                env[key] = val
    elif os.environ.get("PATH"):
        env["PATH"] = os.environ["PATH"]

    if language == "typescript":
        node_bin = shutil.which("node")
        if not node_bin:
            return {"returncode": -1, "stdout": "", "stderr": "node not found", "passed": False}
        cmd = [node_bin, "--experimental-strip-types", script_name]
    else:
        cmd = [sys.executable, "-s", "-E", script_name]

    try:
        completed = subprocess.run(
            cmd,
            cwd=str(ws_copy),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        return {
            "returncode": completed.returncode,
            "stdout": (completed.stdout or "")[:4000],
            "stderr": (completed.stderr or "")[:4000],
            "passed": completed.returncode == 0,
        }
    except subprocess.TimeoutExpired:
        return {"returncode": -2, "stdout": "", "stderr": f"timeout after {timeout_seconds}s", "passed": False}


def _apply_and_gate_public(
    task_dir: Path,
    *,
    language: str,
    editable_files: list[str],
    patch_map: dict[str, str],
) -> dict[str, Any]:
    """Apply patch_map via LocalWorkspaceGuard and run Host CodeGateVerifier + public smoke ONLY."""
    TMP_BASE.mkdir(parents=True, exist_ok=True)
    work_root = Path(tempfile.mkdtemp(prefix=f"abl-gate-{task_dir.name}-", dir=str(TMP_BASE)))
    try:
        ws_copy = work_root / "ws"
        storage = work_root / "storage"
        task_tmp = work_root / "tmp"
        task_tmp.mkdir(parents=True, exist_ok=True)
        shutil.copytree(task_dir / "workspace", ws_copy)

        baseline_sources = {
            rel: (ws_copy / rel).read_text(encoding="utf-8")
            for rel in editable_files
            if (ws_copy / rel).is_file()
        }
        guard = LocalWorkspaceGuard(ws_copy, storage_root=storage, write_allow=tuple(editable_files))
        tool_ops: list[dict[str, Any]] = []
        for idx, (rel, content) in enumerate(patch_map.items()):
            current = guard.read(rel)
            applied = guard.patch(
                rel,
                expected_sha256=current["sha256"],
                content=content,
                operation_id=f"op-gate-{idx}",
                run_id="abl-gate",
            )
            tool_ops.append(
                {
                    "id": f"op-gate-{idx}",
                    "tool_name": "workspace_patch",
                    "status": "completed",
                    "parameters": {"path": rel},
                    "result": applied,
                }
            )

        smoke_name = "smoke.ts" if language == "typescript" else "smoke.py"
        smoke_res = _run_subprocess_in_copy(ws_copy, script_name=smoke_name, language=language, task_tmp=task_tmp)
        tool_ops.append(
            {
                "id": "op-smoke",
                "tool_name": "run_command",
                "status": "completed" if smoke_res["passed"] else "failed",
                "parameters": {"command": smoke_name},
                "result": {"exit_code": smoke_res["returncode"]},
            }
        )

        # Also check strict TypeScript typecheck if TS & local tsc exists
        ts_type_error = None
        tsc_js = ROOT / "web" / "node_modules" / "typescript" / "bin" / "tsc"
        if language == "typescript" and smoke_res["passed"] and tsc_js.is_file():
            node_bin = shutil.which("node")
            if node_bin:
                # Run syntax/type check against workspace TS files without relying on /opt/omniharness
                types_dir = ROOT / "web" / "node_modules" / "@types"
                ts_files = [f for f in editable_files if f.endswith(".ts")]
                if ts_files and types_dir.is_dir():
                    proc = subprocess.run(
                        [
                            node_bin,
                            str(tsc_js),
                            "--noEmit",
                            "--strict",
                            "--target",
                            "ES2022",
                            "--module",
                            "NodeNext",
                            "--moduleResolution",
                            "NodeNext",
                            "--allowImportingTsExtensions",
                            "--skipLibCheck",
                            "--typeRoots",
                            str(types_dir),
                            *ts_files,
                        ],
                        cwd=str(ws_copy),
                        capture_output=True,
                        text=True,
                        timeout=25.0,
                    )
                    if proc.returncode != 0:
                        ts_type_error = (proc.stdout + "\n" + proc.stderr).strip()[:2000]

        pipeline = VerifierPipeline([CodeGateVerifier()], include_plugins=False)
        code_gate = asyncio.run(
            pipeline.run(
                {
                    "tool_operations": tool_ops,
                    "baseline_sources": baseline_sources,
                    "patched_sources": patch_map,
                },
                {"allowed_write_paths": editable_files, "require_command_evidence": True, "preserve_exports": True},
            )
        )
        gate_passed = (
            code_gate["overall_status"] == "PASS"
            and smoke_res["passed"] is True
            and ts_type_error is None
        )
        return {
            "gate_passed": gate_passed,
            "code_gate_status": code_gate["overall_status"],
            "code_gate_findings": [f for r in code_gate["results"] for f in r.get("findings", [])],
            "smoke": smoke_res,
            "ts_type_error": ts_type_error,
        }
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


def _grade_tier2_hidden(
    task_dir: Path,
    *,
    language: str,
    patch_map: dict[str, str] | None,
) -> dict[str, Any]:
    """Independently grade candidate patch_map against hidden/acceptance.{py|ts}."""
    if not patch_map:
        return {"passed": False, "groups_passed": 0, "groups_total": 5, "returncode": -1}
    TMP_BASE.mkdir(parents=True, exist_ok=True)
    work_root = Path(tempfile.mkdtemp(prefix=f"abl-grade-{task_dir.name}-", dir=str(TMP_BASE)))
    try:
        ws_copy = work_root / "ws"
        task_tmp = work_root / "tmp"
        task_tmp.mkdir(parents=True, exist_ok=True)
        shutil.copytree(task_dir / "workspace", ws_copy)
        for rel, content in patch_map.items():
            dst = ws_copy / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")

        hidden_name = "acceptance.ts" if language == "typescript" else "acceptance.py"
        shutil.copy2(task_dir / "hidden" / hidden_name, ws_copy / hidden_name)
        run_res = _run_subprocess_in_copy(
            ws_copy,
            script_name=hidden_name,
            language=language,
            task_tmp=task_tmp,
            timeout_seconds=30.0,
        )
        groups, finished = _parse_omni_groups(run_res["stdout"])
        g_passed = sum(1 for g in groups if g.get("status") == "PASS")
        g_total = len(groups) if groups else 5
        passed = finished and len(groups) > 0 and g_passed == len(groups) and run_res["returncode"] == 0
        return {
            "passed": passed,
            "groups_passed": g_passed,
            "groups_total": g_total,
            "returncode": run_res["returncode"],
            "failed_groups": [g for g in groups if g.get("status") != "PASS"],
        }
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


def _run_tier2_harness_arm(
    client: LiveOmniClient,
    task_meta: dict[str, Any],
    *,
    flash_model: str,
    pro_model: str,
) -> dict[str, Any]:
    """Arm T3: AST workspace_outline + Flash L1 + CodeGate/Smoke Host Gate + Escalation Ladder."""
    tid = task_meta["task_id"]
    lang = task_meta["language"]
    task_dir = OPTIMIZATION_V1_DIR / tid
    editable = _editable_files_for_task(task_dir)
    calls: list[dict[str, Any]] = []

    # L1: Execution-Tier Flash with AST workspace_outline
    prompt_l1 = _build_tier2_prompt(task_dir, include_outline=True)
    call_l1 = client.call_once(model_name=flash_model, prompt=prompt_l1, title=f"abl-T3-L1-{tid}", timeout_seconds=120.0)
    calls.append({"stage": "L1_flash", **call_l1})
    patch_map, parse_err = _extract_file_patch_map(call_l1["answer_text"], editable)

    gate_history: list[dict[str, Any]] = []
    escalated_to_pro = False
    revisions = 0

    def _check_gate(pm: dict[str, str] | None, err: str | None) -> dict[str, Any]:
        if pm is None:
            return {"gate_passed": False, "parse_error": err or "INVALID_JSON"}
        return _apply_and_gate_public(task_dir, language=lang, editable_files=editable, patch_map=pm)

    gate = _check_gate(patch_map, parse_err)
    gate_history.append({"round": 0, "gate_passed": gate["gate_passed"], "code_gate": gate.get("code_gate_status")})

    # L2 Bounded Revise (Round 1: Flash self-repair using deterministic host gate evidence)
    if not gate["gate_passed"]:
        revisions += 1
        diag = json.dumps(gate, ensure_ascii=False, indent=2)[:4000]
        rev1_prompt = (
            prompt_l1
            + "\n\n【宿主确定性门禁失败反馈（第 1 轮受限修订）】\n"
            + f"你的上一版输出未通过宿主 CodeGateVerifier / 公开冒烟检查：\n```json\n{diag}\n```\n"
            + '请精准定位并修复上述问题，重新输出完整合规的 JSON `{"files": {...}}`（不要输出多余文字）。'
        )
        call_r1 = client.call_once(model_name=flash_model, prompt=rev1_prompt, title=f"abl-T3-R1-{tid}", timeout_seconds=120.0)
        calls.append({"stage": "L2_flash_revise", **call_r1})
        pm1, err1 = _extract_file_patch_map(call_r1["answer_text"], editable)
        if pm1 is not None:
            patch_map, parse_err = pm1, None
        else:
            parse_err = err1
        gate = _check_gate(pm1, err1)
        gate_history.append({"round": 1, "gate_passed": gate["gate_passed"], "code_gate": gate.get("code_gate_status")})

    # L3 Escalation Ladder: ONLY if deterministic host gate STILL fails (or high-difficulty multi-file >=4 files
    # fails/warns), escalate to Thinking-Tier Pro!
    if not gate["gate_passed"]:
        revisions += 1
        escalated_to_pro = True
        diag = json.dumps(gate, ensure_ascii=False, indent=2)[:4000]
        rev2_prompt = (
            prompt_l1
            + "\n\n【升级至思考层模型：宿主确定性门禁连续未通过（第 2 轮受限修订）】\n"
            + f"执行层两轮尝试均未通过宿主确定性验证（CodeGateVerifier + 公开冒烟/类型检查）：\n```json\n{diag}\n```\n"
            + '请逐条核对 README 全部边界条件、导出签名、错误码与原子性约束，输出完全修复后的单个 JSON 对象 `{"files": {...}}`。'
        )
        call_r2 = client.call_once(model_name=pro_model, prompt=rev2_prompt, title=f"abl-T3-L3Pro-{tid}", timeout_seconds=150.0)
        calls.append({"stage": "L3_pro_escalate", **call_r2})
        pm2, err2 = _extract_file_patch_map(call_r2["answer_text"], editable)
        if pm2 is not None:
            patch_map, parse_err = pm2, None
        gate = _check_gate(pm2, err2)
        gate_history.append({"round": 2, "gate_passed": gate["gate_passed"], "code_gate": gate.get("code_gate_status")})

    hidden = _grade_tier2_hidden(task_dir, language=lang, patch_map=patch_map)
    total_in = sum(c["input_tokens"] or 0 for c in calls)
    total_out = sum(c["output_tokens"] or 0 for c in calls)
    total_dur = round(sum(c["duration_seconds"] for c in calls), 3)

    return {
        "experiment": "tier2_multifile_ablation",
        "arm_id": f"omniharness_tiered_verified({flash_model}->{pro_model})",
        "task_id": tid,
        "split": task_meta["split"],
        "difficulty": task_meta["difficulty"],
        "language": lang,
        "editable_files_count": len(editable),
        "passed": hidden["passed"] is True,
        "groups_passed": hidden["groups_passed"],
        "groups_total": hidden["groups_total"],
        "public_gate_passed": gate["gate_passed"] is True,
        "revisions_triggered": revisions,
        "escalated_to_pro": escalated_to_pro,
        "calls_count": len(calls),
        "input_tokens": total_in,
        "output_tokens": total_out,
        "total_tokens": total_in + total_out,
        "cost_usd": None,
        "duration_seconds": total_dur,
        "gate_history": gate_history,
        "run_ids": [c["run_id"] for c in calls],
    }


def run_tier2_experiment(
    client: LiveOmniClient,
    *,
    out_dir: Path,
    flash_model: str,
    pro_model: str,
) -> list[dict[str, Any]]:
    discovery = discover_tier2_workspace_tasks()
    tasks = discovery["tasks"]
    assert len(tasks) == 9, f"Expected 9 Tier 2 tasks, got {len(tasks)}"

    ckpt_file = out_dir / "tier2-ablation-attempts.jsonl"
    existing: dict[tuple[str, str], dict[str, Any]] = {}
    if ckpt_file.is_file():
        for line in ckpt_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                existing[(rec["arm_id"], rec["task_id"])] = rec

    def _save(rec: dict[str, Any]) -> None:
        existing[(rec["arm_id"], rec["task_id"])] = rec
        with ckpt_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    results: list[dict[str, Any]] = []
    for meta in tasks:
        tid = meta["task_id"]
        lang = meta["language"]
        task_dir = OPTIMIZATION_V1_DIR / tid
        editable = _editable_files_for_task(task_dir)

        # Arm T1: Flash single-shot (no outline, no verifier/revise)
        arm1 = f"{flash_model}::single_shot"
        if (arm1, tid) in existing:
            results.append(existing[(arm1, tid)])
        else:
            prompt = _build_tier2_prompt(task_dir, include_outline=False)
            call = client.call_once(model_name=flash_model, prompt=prompt, title=f"abl-T1-{tid}", timeout_seconds=120.0)
            pm, parse_err = _extract_file_patch_map(call["answer_text"], editable)
            hidden = _grade_tier2_hidden(task_dir, language=lang, patch_map=pm)
            rec = {
                "experiment": "tier2_multifile_ablation",
                "arm_id": arm1,
                "task_id": tid,
                "split": meta["split"],
                "difficulty": meta["difficulty"],
                "language": lang,
                "editable_files_count": len(editable),
                "passed": hidden["passed"] is True,
                "groups_passed": hidden["groups_passed"],
                "groups_total": hidden["groups_total"],
                "parse_error": parse_err,
                "revisions_triggered": 0,
                "escalated_to_pro": False,
                "calls_count": 1,
                "input_tokens": call["input_tokens"],
                "output_tokens": call["output_tokens"],
                "total_tokens": call["total_tokens"],
                "cost_usd": None,
                "duration_seconds": call["duration_seconds"],
                "run_ids": [call["run_id"]],
            }
            _save(rec)
            results.append(rec)
            print(
                f"[Tier2] {arm1} | {tid} ({meta['difficulty']}/{lang}) -> "
                f"passed={rec['passed']} ({rec['groups_passed']}/{rec['groups_total']}) tok={rec['total_tokens']}",
                flush=True,
            )

        # Arm T2: Pro single-shot (no outline, no verifier/revise)
        arm2 = f"{pro_model}::single_shot"
        if (arm2, tid) in existing:
            results.append(existing[(arm2, tid)])
        else:
            prompt = _build_tier2_prompt(task_dir, include_outline=False)
            call = client.call_once(model_name=pro_model, prompt=prompt, title=f"abl-T2-{tid}", timeout_seconds=150.0)
            pm, parse_err = _extract_file_patch_map(call["answer_text"], editable)
            hidden = _grade_tier2_hidden(task_dir, language=lang, patch_map=pm)
            rec = {
                "experiment": "tier2_multifile_ablation",
                "arm_id": arm2,
                "task_id": tid,
                "split": meta["split"],
                "difficulty": meta["difficulty"],
                "language": lang,
                "editable_files_count": len(editable),
                "passed": hidden["passed"] is True,
                "groups_passed": hidden["groups_passed"],
                "groups_total": hidden["groups_total"],
                "parse_error": parse_err,
                "revisions_triggered": 0,
                "escalated_to_pro": False,
                "calls_count": 1,
                "input_tokens": call["input_tokens"],
                "output_tokens": call["output_tokens"],
                "total_tokens": call["total_tokens"],
                "cost_usd": None,
                "duration_seconds": call["duration_seconds"],
                "run_ids": [call["run_id"]],
            }
            _save(rec)
            results.append(rec)
            print(
                f"[Tier2] {arm2} | {tid} ({meta['difficulty']}/{lang}) -> "
                f"passed={rec['passed']} ({rec['groups_passed']}/{rec['groups_total']}) tok={rec['total_tokens']}",
                flush=True,
            )

        # Arm T3: OmniHarness (AST outline + Flash L1 + CodeGate/Smoke Host Gate + Escalation Ladder)
        arm3 = f"omniharness_tiered_verified({flash_model}->{pro_model})"
        if (arm3, tid) in existing:
            results.append(existing[(arm3, tid)])
        else:
            rec = _run_tier2_harness_arm(client, meta, flash_model=flash_model, pro_model=pro_model)
            _save(rec)
            results.append(rec)
            print(
                f"[Tier2] {arm3} | {tid} ({meta['difficulty']}/{lang}) -> "
                f"passed={rec['passed']} ({rec['groups_passed']}/{rec['groups_total']}) "
                f"rev={rec['revisions_triggered']} esc={rec['escalated_to_pro']} tok={rec['total_tokens']}",
                flush=True,
            )

    return results


def _summarize_experiment(records: list[dict[str, Any]]) -> dict[str, Any]:
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        by_arm.setdefault(rec["arm_id"], []).append(rec)

    arms_summary: list[dict[str, Any]] = []
    for arm_id, items in by_arm.items():
        total = len(items)
        passed = sum(1 for x in items if x["passed"] is True)
        in_tok = sum(x["input_tokens"] or 0 for x in items)
        out_tok = sum(x["output_tokens"] or 0 for x in items)
        tot_tok = sum(x["total_tokens"] or 0 for x in items)
        dur = round(sum(x["duration_seconds"] for x in items), 3)
        calls = sum(x.get("calls_count", 1) for x in items)
        esc = sum(1 for x in items if x.get("escalated_to_pro"))
        groups_passed = sum(x.get("groups_passed", 0) for x in items)
        groups_total = sum(x.get("groups_total", 0) for x in items)
        checks_passed = sum(x.get("checks_passed", 0) for x in items)
        checks_total = sum(x.get("checks_total", 0) for x in items)
        eff_tok = round(tot_tok / passed, 2) if passed > 0 else None

        arms_summary.append(
            {
                "arm_id": arm_id,
                "tasks_total": total,
                "tasks_passed": passed,
                "pass_rate": round(passed / total, 4) if total else None,
                "pass_rate_ci95": _wilson_ci95(passed, total),
                "sub_checks_passed": groups_passed if groups_total else checks_passed,
                "sub_checks_total": groups_total if groups_total else checks_total,
                "calls_total": calls,
                "pro_escalations": esc,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": tot_tok,
                "effective_tokens_per_success": eff_tok,
                "total_duration_seconds": dur,
                "cost_usd": None,
            }
        )

    # Mark Pareto frontier on (pass_rate maximize, effective_tokens_per_success minimize)
    pareto_ids: list[str] = []
    for arm in arms_summary:
        pr = arm["pass_rate"]
        eff = arm["effective_tokens_per_success"]
        if pr is None or eff is None:
            arm["pareto_optimal"] = False
            continue
        dominated = any(
            other is not arm
            and other["pass_rate"] is not None
            and other["effective_tokens_per_success"] is not None
            and other["pass_rate"] >= pr
            and other["effective_tokens_per_success"] <= eff
            and (other["pass_rate"] > pr or other["effective_tokens_per_success"] < eff)
            for other in arms_summary
        )
        arm["pareto_optimal"] = not dominated
        if not dominated:
            pareto_ids.append(arm["arm_id"])

    return {"arms": arms_summary, "pareto_frontier_arm_ids": pareto_ids, "records": records}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OmniHarness leak-free Research & Tier 2 paired ablation runner")
    parser.add_argument("--experiment", choices=("research", "tier2", "all"), default="all")
    parser.add_argument("--flash-model", default=DEFAULT_FLASH_MODEL)
    parser.add_argument("--pro-model", default=DEFAULT_PRO_MODEL)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT / ".omniharness" / "ablation-20261208",
    )
    args = parser.parse_args(argv)

    integrity_before = verify_eval_integrity(root=ROOT)
    if integrity_before.get("passed") is not True:
        raise SystemExit("Frozen baseline integrity failed before experiment.")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    client = LiveOmniClient(BASE_URL)
    report: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "flash_model": args.flash_model,
        "pro_model": args.pro_model,
        "holdout_split_c_touched": False,
        "hidden_acceptance_leaked": False,
        "cost_usd": None,
    }

    if args.experiment in ("research", "all"):
        res_records = run_research_experiment(
            client, out_dir=args.out_dir, flash_model=args.flash_model, pro_model=args.pro_model
        )
        report["research_split_ab"] = _summarize_experiment(res_records)

    if args.experiment in ("tier2", "all"):
        t2_records = run_tier2_experiment(
            client, out_dir=args.out_dir, flash_model=args.flash_model, pro_model=args.pro_model
        )
        report["tier2_multifile_9repos"] = _summarize_experiment(t2_records)

    integrity_after = verify_eval_integrity(root=ROOT)
    report["frozen_baseline_integrity_after"] = integrity_after.get("passed") is True

    summary_path = args.out_dir / "ablation-summary.json"
    summary_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n=== ABLATION SUMMARY WRITTEN TO {summary_path} ===", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
