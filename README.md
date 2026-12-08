<p align="center">
  <img src="docs/assets/omniharness-banner.svg" alt="OmniHarness — Build with context. Work with confidence." width="100%" />
</p>

<p align="center">
  <strong>可验证、故障封闭、自带防污染评测闭环的本地 Agent 运行时。</strong><br />
  Not another chat UI — the verifiable execution kernel between LLMs and real workspaces.
</p>

<p align="center">
  <a href="#为什么是-omniharness">核心差异</a> ·
  <a href="#实证评测与配对消融">实证评测</a> ·
  <a href="#你可以用它做什么">能力全景</a> ·
  <a href="#cli--python-sdk--mcp-server">CLI / SDK / MCP</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#可信宪章与当前边界">可信宪章</a> ·
  <a href="#致谢">致谢</a>
</p>

<p align="center">
  <strong>故障封闭（Fail-Closed）</strong> &nbsp; / &nbsp; <strong>宿主见证证据链</strong> &nbsp; / &nbsp; <strong>可离线验真回执</strong> &nbsp; / &nbsp; <strong>防泄题科学评测</strong>
</p>

> **项目状态：发布候选开发预览（`M4-preview` + G4/G5/G6 评测与可信内核）。** OmniHarness 已具备本地免配对工作台、持久状态机、受控工作区与隔离沙箱、宿主确定性验证管线、`.omnirun.json` 离线验真回执、双向 MCP Server 与 HarnessBench 混沌测试，仍在持续验证和演进。

## 为什么是 OmniHarness

当底层大模型本身越来越强，真正卡住工程落地与科研可信度的瓶颈，早已不是“能不能写一段代码”，而是：**敢不敢让它动真实项目？断网崩溃怎么不重复扣费和破坏？模型说“测试全通过”凭什么信它？换模型或策略到底省没省 Token？**

| 工程与科研维度 | 常见乐观派 Agent 框架 / Chat WebUI | OmniHarness（可验证、故障封闭运行时） |
| --- | --- | --- |
| **故障与未知副作用** | 失败自动重试，容易造成重复扣费或脏写入 | **租约围栏 + 操作幂等账本**：结果未知严格保留 `uncertain` / `pending_review`，绝不盲目重放或伪造成功 |
| **测试与结论核对** | 轻信 LLM 口头宣称的 `All tests passed` | **宿主事实 vs 模型声明分离**：零模型调用 `VerifierPlugin` 管线核验补丁边界、退出码矛盾、复合 Shell 遮蔽与引文真实性 |
| **可审计交付证明** | 仅存散落对话日志，难以离线复用 | **`.omnirun.json` 签名执行回执**：规范 SHA256 哈希链 + 本机 HMAC 见证，支持 `omniharness verify-receipt` 单字节篡改检出 |
| **文件修改与回滚** | 直接覆盖原项目，出错手工还原 | **物理身份 Broker + SHA256 局部补丁**：冲突零覆盖，支持单补丁及终态整次 Run 逆序安全回滚（检测外部漂移立即拒止） |
| **评测与策略优化** | 易泄题、缺盲测、估算虚假费用 | **A/B/C 冻结防火墙 + PEP 578/Node 隔离 + 只读 G5 参谋**：费用未知恒为 `null`，附 Wilson 95% CI 与帕累托前沿分析 |

在项目探索过程中，我们了解到 DeepSeek 开源的 [Super-agent 研究原型](https://github.com/deepseek-ai/dsh-superagent-prototype)，发现它在任务统筹与 Agent 协作等方面与我们的设想有相近之处。我们已参考其部分设计思路，后续也可能结合实际需求，进一步借鉴其方法或基于其开源框架开展开发。

## 工作台预览

![OmniHarness 清雅素瓷工作台：示例对话与运行详情](docs/assets/workbench-demo.png)

![OmniHarness 系统与评测观测台：G5 只读策略参谋与同预算对照](docs/assets/observatory-demo.png)

<sub>截图来自隔离浏览器测试，使用模拟模型与脱敏示例数据；界面内容不代表真实用户任务或线上服务状态。</sub>

## 实证评测与配对消融

OmniHarness 坚持**可复现、防泄题、敢亮反例**的三层实证体系（4 个冻结基线文件 `2026-11-28.1` 全程 0 字节改动，Holdout Split C 严格防火墙隔离，`cost_usd` 恒保持 `null`）：

![OmniHarness 2026-12-08 真实模型配对消融：Tier 2 九仓库多文件工程与 Research Split A/B](docs/assets/omniharness_ablation_benchmark.png)

![OmniHarness Tier 1 冻结 20 题基准（G4/G6）与 G5 同预算五策略节流对照](docs/assets/omniharness_eval_overview.png)

| 评测层级 | 规模与协议 | 核心实测结果 | 详细验证报告 |
| --- | --- | --- | --- |
| **Tier 1 · 冻结 20 题（G4/G5/G6）** | Split A(8) / Split B(6×2) / 冻结单次 Holdout C(6×2) | 全集 **`16/20` (`80.0%`)**（Python `100%`、TS `100%`、Holdout C `8/12 = 66.7%` 方差 `0.0`）；G5 同预算策略节流 **`-63.9%`** 等效单胜 Token | [2026-12-05 发布候选验证](docs/validation/2026-12-05-release-candidate-g4-g5-g6.md) |
| **Tier 2 · 多文件代码仓（9 仓库 / 45 组隐藏验收）** | 离线隔离自测 + 真实在线模型 3 臂配对消融（0 接触 Split C） | 隔离自测 **`18/18`**；真机消融将 `glm-5.3-flash` 从 `4/9`（`20/45 = 44.4%`）抬升至 **`6/9`（`41/45 = 91.1%`, +46.7 pp）**，中等难度达成 **`15/15 (100%)`** 并在 `formal-medium-cache` 同时击败裸 Flash (`0/5`) 与裸 `glm-5.4` (`4/5`)；同时如实记录盲目 Flash-First 超时拖慢总时延（`1,681s` vs `129s`）与浅公开烟测早停反例 | [2026-12-08 配对消融验证](docs/validation/2026-12-08-tier2-and-research-ablation.md) |
| **Tier 3 · 混沌故障与认知诚实基准** | 7 项离线端到端实探针 | **`7/7` (`100%`)**（断网不重放、`.omnirun.json` 单字节篡改检出、外链逃逸拒止、复合 Shell 遮蔽与冲突漂移回滚拒止） | `omniharness bench --all` |
| **架构与安全防线** | 114 个顶层模块 + PEP 578 / Node 24 隔离读面探针 | **`114/114`** 七域归属完整、`0` 边界违规；隔离读面 **`3/3 blocked`**；冻结基线 **`4/4`** | [ARCHITECTURE.md](ARCHITECTURE.md) |

## 你可以用它做什么

| 能力 | 当前实现与使用边界 |
| --- | --- |
| **接入自己的模型** | 提供 OpenAI、Anthropic、Gemini 和 OpenAI-compatible 适配器；支持单项 `json_mode` 能力探测（OpenAI / OpenAI-compatible）与显式阶段开关；具体模型和工具调用能力以实际连接测试为准。项目不提供模型账户或 API Key。 |
| **从对话走向任务** | 在工作台中发起聊天或 Agent 任务；模型、工作区授权和上下文配置在任务开始时固定；支持按阶段绑定模型、无写冲突子任务受控并行，以及默认关闭的可选受限修订闭环（`OMNI_REVIEW_REVISION_POLICY=bounded`）。Agent 和工具需要分别启用并通过就绪检查。 |
| **与项目文件协作** | 登记并授权工作区后，Agent 可以读取、搜索及通过带版本校验的补丁修改允许的文件；并发修改会触发冲突检查；任务结束后支持对无外部漂移的单个补丁执行受控安全人工回滚。 |
| **在沙箱中运行命令** | 命令在过滤后的项目快照中执行；沙箱内的文件更改不会自动写回原项目；复合 Shell 命令会附加退出码覆盖范围元数据并在前端展示警告。工具使用需要完成独立 broker 与沙箱控制器配置。 |
| **查看执行过程** | 任务、事件、统一 Diff 补丁视图、阶段耗时时间线、工具结果、流完整性诊断与完整日志工件会被保存；支持可选的后置审查失败降级交付（`OMNI_REVIEW_FAILURE_POLICY=deliver_unreviewed`）并显式区分未审查状态。 |
| **管理上下文** | 支持按策略整理历史、摘要和工具结果；记录中的输入估算与供应商报告的缓存用量分开，缺失的信息保持未知。 |
| **宿主确定性核验与回执** | 内置 `CodeGate`、`ResearchGrounding` 与 `ClaimConsistency` 三个零模型调用 `VerifierPlugin`（支持第三方只读插件扩展）；一键导出带 SHA256 哈希链与本机 HMAC 见证的 `.omnirun.json` 回执，支持单字节篡改离线验真与终态 Run 逆序安全批量回滚。 |
| **认知省流工具与隔离计算** | 新增 AST/TS 结构大纲工具 `workspace_outline` 与 PEP 578 + AST 白名单隔离计算沙箱 `sandbox_calc`（支持精确 `Decimal`/统计/单位换算），减少盲读上下文膨胀并消除心算误差。 |
| **双向 MCP 与嵌入 SDK** | 既可受控消费外部 MCP HTTP 工具，也可通过 `omniharness serve-mcp` 将自身的受控工作区、隔离计算与回执验真能力暴露给外部 IDE/Agent，并提供 `omniharness.sdk` Python 嵌入接口。 |

## CLI / Python SDK / MCP Server

除「清雅素瓷」本地 Web 工作台外，核心可信内核支持直接通过 CLI、Python SDK 与标准 MCP Server 调用：

```powershell
# 1. 离线验证导出的 .omnirun.json 执行回执（检出单字节篡改）
uv run omniharness verify-receipt .\omniharness-run.omnirun.json

# 2. 提取工作区高信息密度 AST / TS 符号大纲（自动排除凭据与符号链接）
uv run omniharness outline .\src

# 3. 在 PEP 578 无网络隔离沙箱内执行精确 Decimal 计算
uv run omniharness calc "sum(Decimal(str(x)) for x in values)" --vars '{"values":["0.1","0.2","4.55"]}'

# 4. 作为可信 MCP Server 接入外部 IDE/Agent（默认严格只读；写操作需显式 --allow-write）
uv run omniharness serve-mcp --workspace ./your-repo

# 5. 运行 HarnessBench 离线混沌故障、认知诚实基准与 Tier 2 多文件仓库隔离自测（18/18 + 7/7）
uv run omniharness bench --tier2-selftest

# 6. 零 Docker 60 秒单进程 Lite Mode（自动初始化 SQLite + 内嵌 Worker + 只读工作区大纲）
uv run omniharness lite --workspace . --port 8799
```

```python
from omniharness.sdk import calc_isolated, outline_workspace, verify_research_output

outline = outline_workspace("./src")
calc = calc_isolated("sum(Decimal(str(x)) for x in items)", variables={"items": ["1.25", "3.60"]})
verdict = verify_research_output(answer_json, documents, cutoff="2026-06-30")
```

## 它是如何工作的

![OmniHarness 架构示意图](docs/assets/README-architecture.svg)

工作台向本地 API 提交任务，Worker 按任务固定的模型与配置推进执行。任务状态、检查点和工具结果被持久化；需要访问文件时，工具遵守工作区授权。命令在独立快照中运行，正常的原项目修改通过受控补丁完成。

当系统无法确认已派发请求的结果时，它会保留待核对状态，而不是把未知结果写成成功。**运行记录有助于追溯，不等同于保证回答正确，也不等同于自动撤销已发生的外部操作。**

## 快速开始

### 1. 准备环境

- Windows PowerShell，或 Linux / macOS shell。
- 可运行 Linux 容器的 Docker Engine 和 Docker Compose v2；首次构建需要获取项目依赖。
- 自行准备的模型服务和 API Key。模型可用性、上下文窗口及工具调用支持取决于所选供应商。

Windows 使用已准备好的专用 WSL2 Docker Engine 时，需要显式选择对应发行版；详细要求见 [安装、诊断与备份](docs/install.md)。

### 2. 启动工作台

在项目根目录运行：

**Windows PowerShell**

```powershell
.\scripts\start.ps1
.\scripts\pair.ps1
```

**Linux / macOS**

```sh
sh scripts/start.sh
sh scripts/pair.sh
```

打开启动脚本显示的本机地址（默认 `http://127.0.0.1:8787`），使用一次性配对码连接浏览器，然后在「模型连接」中配置自己的模型。不要公开配对码、API Key、数据目录或密钥目录。

### 3. 按需启用 Agent 与工具

默认配置只开启普通聊天，Agent 执行需显式启用，并通过 PostgreSQL 和检查点就绪检查。工具还需要额外完成授权、broker 和沙箱控制器配置；设置开关本身不代表这些服务已就绪。

在 Windows PowerShell 会话中启用 Agent 的示例：

```powershell
$env:OMNI_ENABLE_AGENT = 'true'
.\scripts\start.ps1
```

具体配置、模型能力探测、工具授权、审批及已知部署限制，请先阅读 [工具与上下文](docs/M4-tools-context.md) 和 [安装说明](docs/install.md)。首次启动、更新已有实例或迁移环境前，应保留数据库、主密钥和完整备份。

<details>
<summary><strong>仅用于聊天开发的 SQLite 预览</strong></summary>

准备 uv、Python 3.12 和 Node.js 24，在项目根目录运行：

```powershell
uv sync --python 3.12
cd web
npm ci
npm run build
cd ..
.\scripts\dev.ps1 start
```

SQLite 入口用于聊天开发预览，**不支持 Agent 执行**。SQLite 数据不会自动迁入 Compose PostgreSQL；请在切换部署前保留原有数据与密钥。其他操作见 [安装说明](docs/install.md)。

</details>

## 可信宪章与当前边界

- 当前处于 **M4 开发预览阶段**。不同模型、供应商、操作系统及部署方式需要分别验证，实际行为以各自测试记录为准。
- 已有 V3 上下文策略、运行观察、复合命令退出码覆盖提示和有限的命令退出码矛盾核对；提示仅覆盖可以明确关联工具工件的特定情况，**不构成通用事实核查，也不能消除所有幻觉**。
- 结果未知的外部请求不能安全地一律重试；取消也不保证远端请求未发生，已经修改的文件不会自动回滚；已实现的手动单补丁回滚仅在终态任务、无活跃工作区租约且目标文件仍匹配 `after_sha256` 时可执行。
- 可选的后置审查降级开关（`OMNI_REVIEW_FAILURE_POLICY=deliver_unreviewed`，默认关闭）仅在执行产物已落盘且无未知工具操作时保留已完成产物并标注审查未完成，可选的受限修订开关（`OMNI_REVIEW_REVISION_POLICY=bounded`，默认关闭）在预算与安全边界内允许有限次 `Review -> Revise` 返工；两者均不等同于无条件保证独立审查通过。
- 独立沙箱创建与回收服务已有源码和隔离验证，默认不自动启用；上线仍需要按实际部署环境完成存储、备份、恢复和故障验收。
- 工具沙箱基于容器，不能视为对恶意本机管理员或所有宿主风险的完整隔离。工作区、插件、MCP 服务和模型供应商都应按自身信任边界选择。
- 当前测试记录包含成功案例，也包含中等开发任务未在预算内完成、测试题口径需澄清等发现；单次任务不足以证明 V3 在成功率、缓存或成本上优于其他策略。
- 长上下文、请求恢复、原生流式审查、离线 20 题确定性评测评分器（`scripts/m5_evaluate.py`）与诊断自愈选项（`scripts/doctor.ps1 -Fix`）正在持续验证中；真实模型对照评测与长响应未知项仍需在明确预算下继续观察，详见 [原生流式审查记录](docs/validation/2026-11-16-native-review.md)、[流诊断与审查降级说明](docs/validation/2026-11-18-review-degradation-and-stream-diagnostics.md)、[协作契约与多路并行说明](docs/validation/2026-11-18-collaboration-resilience-and-hygiene.md) 与 [JSON 模式探测、受限修订、补丁回滚与评测引擎验证](docs/validation/2026-11-23-json-probe-revision-rollback-and-g4-evaluator.md)。
- 完整的研究工作流、自动修订闭环和跨项目长期记忆仍需后续建设；项目不提供模型中转或保证供应商可用。

## 开发与验证

```powershell
uv run python -m pytest -q
uv run ruff check src tests scripts
uv run python scripts/runtime_probe.py
cd web
npm test
npm run build
```

PostgreSQL 集成测试需要显式设置专用的 `OMNI_TEST_POSTGRES_URL`，并使用测试数据库 `omniharness_test`。测试被跳过并不代表通过；Mock、离线测试、真实沙箱与真实模型测试分别证明不同范围。真实模型请求可能产生供应商费用。

## 接下来的方向

- **让执行更可靠：** 继续完善沙箱创建、回收和故障恢复，并在正式启用前验证备份与恢复链。
- **让过程更容易核对：** 让命令、日志与证据之间的关联更清楚，始终区分模型结论与工具记录。
- **让上下文有据可评估：** 使用独立验收、明确预算及可复现任务，验证长上下文处理与不同策略的实际效果。
- **让上手与贡献更顺畅：** 改善文档、安装体验和跨环境验证，逐步建立可复现的构建与发布流程。

这些是项目方向，不代表上述能力已经全部完成。

## 文档导航

- [微内核七域分层架构与审计（ARCHITECTURE.md）](ARCHITECTURE.md)
- [安装、运行与备份](docs/install.md)
- [M4 工具、授权与上下文](docs/M4-tools-context.md)
- [M4 实施记录与验证范围](docs/M4-implementation.md)
- [单模型与多模型对比方法](docs/M4-evaluation.md)
- [插件开发与示例](docs/plugins.md)
- [固定评测任务集](examples/evaluation/README.md)
- [独立沙箱创建与回收服务](docs/sandbox-creation-service.md)
- [长上下文、原生流式与请求恢复验证](docs/validation/2026-11-16-native-review.md)
- [流完整性细分诊断与审查降级交付验证](docs/validation/2026-11-18-review-degradation-and-stream-diagnostics.md)
- [多阶段协作契约、无冲突多路并行与工程治理验证](docs/validation/2026-11-18-collaboration-resilience-and-hygiene.md)
- [JSON 模式探测、受限修订、补丁回滚与评测引擎验证](docs/validation/2026-11-23-json-probe-revision-rollback-and-g4-evaluator.md)
- [发布候选验证：通用执行契约、G5 只读策略参谋与 G6 Holdout C](docs/validation/2026-12-05-release-candidate-g4-g5-g6.md)
- [真实模型配对消融验证：Research A/B 与 Tier 2 九仓库多文件工程](docs/validation/2026-12-08-tier2-and-research-ablation.md)

## 致谢

感谢 **腾讯云 AI 校园大使计划**，让我有机会使用 **WorkBuddy**，并在项目探索中尝试十余种不同的模型。这份支持让我能够不断比较、验证和打磨想法。

也感谢每一位给我提供思路、提出建议、参与讨论和给予支持的朋友。许多看似细小的提醒，都让这个项目离真正好用更近了一步。谢谢你们一路同行。

---

本项目使用 [MIT License](LICENSE)。模型服务由用户自行选择和配置；使用外部模型或服务时，相关数据会发送至所选服务提供方。
