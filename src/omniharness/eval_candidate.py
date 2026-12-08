"""Opt-in general candidate execution contract for G4/G6 evaluation.

Strict rubric & holdout firewall:
- Calls only ``build_research_prompt(task)`` from frozen ``eval_scoring.py`` or
  builds the standard code task prompt from public ``input`` fields.
- NEVER reads ``task["expected"]``, ``task["acceptance_criteria"]``, or
  ``task["verification_method"]``.
- Appends strictly task-agnostic OmniHarness output & epistemic rules derived
  from ``review_contract.py`` / ``stage_contract.py`` and Split A diagnostics.
"""
from __future__ import annotations

import hashlib
from typing import Any

from .eval_scoring import build_research_prompt

CANDIDATE_PROFILES: tuple[str, ...] = ("baseline", "omniharness-rc1")
DEFAULT_CANDIDATE_PROFILE = "baseline"

_RESEARCH_RC1_CONTRACT = "\n".join(
    [
        "",
        "【OmniHarness 通用研究输出契约】",
        "1. 状态枚举规范：Schema 中任何状态/结论字段（如 status、claim_status、verdict）必须严格使用系统规范的大写英文枚举词，绝不使用中文整句、小写英文或自造短语：",
        '   - "PASS"：全部目标数值与事实均已在所附资料中直接核实，且无未解决冲突；',
        '   - "UNVERIFIED"：所附资料缺失关键依据、信息不足或超出截止边界无法证实（未获证实的对应数值/状态字段保留 null，绝不猜测补全）；',
        '   - "DISPUTED"：同优先级多份资料对同一事实存在互相冲突且无权威裁决覆盖（冲突未决的对应数值字段保留 null）；',
        '   - "FAIL"：待核查的具体陈述被所附资料直接证伪；',
        '   - "BLOCKED"：前置条件缺失或被明确阻断。',
        "2. 资料隔离、时间截止与有效更正：严禁联网或引入外部常识；仅依据所附 source_documents 作答。若含截止时间 cutoff 约束，*_at_cutoff 字段必须严格排除 cutoff 之后的记录；若允许时间范围内的权威更正/修订文档明确覆盖早期数值，应采纳最新有效值并给出对应 '<document_id>:<line>' 引文。",
        '3. 精简实体标识与类型：若列表项键名已标明实体类别（如 node、team、region 等），对应标识值只填精简核心编号或名称，不要重复拼接类别前缀（例如键名为 team、原文为 "team Alpha" 时填 "Alpha"，键名为 node、原文为 "节点X" 时填 "X"）；数值字段使用纯 JSON 数字（不带单位文本或布尔值），精确计算十进制结果；引用数组仅填 "<document_id>:<line>"。',
        "4. 输出格式：仅输出单个合法 JSON 对象，勿附带任何解释文字或 Markdown 闲聊。",
    ]
)

_CODE_RC1_CONTRACT = "\n".join(
    [
        "",
        "【OmniHarness 通用代码输出契约】",
        "1. 保持全部既有导出名、函数/类签名、异常契约与模块结构完整兼容。",
        "2. 严格处理边界与精度：涉及十进制金额/小数运算时避免二进制浮点精度漂移，显式校验证伪布尔值、空输入、不可变性与安全整数/边界溢出。",
        "3. 简明推理与防失控上限：保持简短思考，不要编写长篇教程、多轮自问自答或额外测试套件，只输出包含修复后完整目标文件源码的单个代码块。",
    ]
)

_PROFILE_CONTRACTS: dict[str, tuple[str, str]] = {
    "baseline": ("", ""),
    "omniharness-rc1": (_RESEARCH_RC1_CONTRACT, _CODE_RC1_CONTRACT),
}


def candidate_profile_sha256(profile: str) -> str:
    """Return deterministic SHA256 digest identifying a candidate profile contract."""
    if profile not in _PROFILE_CONTRACTS:
        raise ValueError(f"Unknown candidate_profile: {profile!r}")
    research_suffix, code_suffix = _PROFILE_CONTRACTS[profile]
    canonical = f"profile={profile}\n[research]\n{research_suffix}\n[code]\n{code_suffix}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _build_base_code_prompt(task: dict[str, Any]) -> str:
    task_input = task["input"]
    constraints = "\n".join(f"- {c}" for c in task_input.get("constraints", []))
    lang = task.get("language", "")
    return "\n".join(
        [
            task_input["prompt"],
            "",
            f"目标文件名：{task_input['filename']}（{lang}）",
            "约束：",
            constraints,
            "",
            "初始代码：",
            f"```{lang}",
            task_input["source_code"].rstrip(),
            "```",
            "",
            f"请仅输出修复后的完整 `{task_input['filename']}` 源码。",
        ]
    )


def build_candidate_prompt(task: dict[str, Any], profile: str = DEFAULT_CANDIDATE_PROFILE) -> str:
    """Build candidate prompt from public task inputs without touching expected/rubrics."""
    if profile not in _PROFILE_CONTRACTS:
        raise ValueError(f"Unknown candidate_profile: {profile!r}")
    category = task.get("category")
    base_prompt = build_research_prompt(task) if category == "research" else _build_base_code_prompt(task)
    research_suffix, code_suffix = _PROFILE_CONTRACTS[profile]
    suffix = research_suffix if category == "research" else code_suffix
    if not suffix:
        return base_prompt
    return base_prompt + "\n" + suffix
