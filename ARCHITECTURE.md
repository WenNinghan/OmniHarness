# OmniHarness 微内核分层架构（7-Domain Micro-Kernel）

OmniHarness 的核心不是聊天气泡，而是一套 **可验证、故障封闭（Fail-Closed）、自带防污染评测闭环的多模型 Agent 运行时内核**。为保证所有历史持久化 Run 回放兼容以及 4 个 `2026-11-28.1` 冻结评测基线文件的字节级不变性，系统在保持既有底层模块路径稳定的同时，对外通过 **7 个职责清晰的高层领域子包** 组织能力，并由 [scripts/architecture_audit.py](scripts/architecture_audit.py) 执行 100% 模块归属与跨层依赖边界审计。

## 1. 七域分层拓扑

```
┌────────────────────────────────────────────────────────────────────────────┐
│  interfaces/   FastAPI Web Console · CLI (omniharness) · SDK · MCP Server  │
├────────────────────────────────────────────────────────────────────────────┤
│  verify/       Deterministic VerifierPipeline · Evidence · .omnirun.json   │
│  eval/         Frozen Integrity · PEP578/Node Isolation · HarnessBench·G5  │
├────────────────────────────────────────────────────────────────────────────┤
│  runtime/      Stage Orchestrator · Context V1–V3 · Providers · Lite Mode  │
│  workspace/    Physical-Identity WorkspaceIO · Broker · Outline · Rollback │
│  isolation/    OpenSandbox Adapter · Creation Witness · PEP578 Calc        │
├────────────────────────────────────────────────────────────────────────────┤
│  kernel/       SQLAlchemy Models · Run/Event/Budget Ledger · Fencing · Sec │
└────────────────────────────────────────────────────────────────────────────┘
```

## 2. 推荐领域导入入口

| 领域子包 | 职责边界 | 核心公开入口 |
| --- | --- | --- |
| `omniharness.kernel` | 持久化状态机、原子预算、租约围栏、主密钥与配置 | `Settings`, `Run`, `ToolOperation`, `SecretStore`, `ArtifactStore`, `reserve_invocation` |
| `omniharness.runtime` | 多阶段图编排、上下文策略（V1–V3）、模型适配器与零 Docker Lite Mode | `Worker`, `ContextPolicyV3`, `CollaborationPlan`, `independent_batch`, `create_lite_app` |
| `omniharness.workspace` | 原项目受控 IO、局部 Hunk 补丁、AST 符号大纲、安全人工/批量回滚 | `WorkspaceIO`, `create_broker_app`, `outline_directory`, `rollback_patch`, `rollback_run_patches` |
| `omniharness.isolation` | 硬化容器沙箱执行、创建双见证与 PEP 578 无网络精确计算 | `SandboxConfig`, `SandboxExecutor`, `run_isolated_calc`, `validate_calc_code` |
| `omniharness.verify` | 零模型确定性验证器管线、退出码/声明审计、可离线验真回执 | `VerifierPipeline`, `CodeGateVerifier`, `ResearchGroundingVerifier`, `ClaimConsistencyVerifier`, `build_run_receipt`, `verify_run_receipt` |
| `omniharness.eval` | 冻结基线完整性、运行时隔离子进程、HarnessBench、只读 G5 帕累托参谋 | `verify_eval_integrity`, `probe_isolated_read_surface`, `run_harness_bench`, `build_advisor_report` |
| `omniharness.interfaces` | 外部接入层：FastAPI、CLI、Python SDK、双向 MCP Server | `create_app`, `cli_main`, `LocalWorkspaceGuard`, `create_omniharness_mcp_server` |

## 3. 生命周期分层（Stable Core vs Legacy vs Experimental）

为消除“地质沉积层”对研发与外部评审的干扰，仓库内每个 Python 模块均被显式归类至唯一所有权域：

- **Stable Core（7 个主域）**：当前发布候选与未来 `v1.0` 的主干能力。
- **Legacy Compat**：历史维护工具（`legacy_tool_retirement`）与冻结旧阶段协议（`v3`–`v9` 兼容分支），仅用于历史 Run 无损恢复，不向其新增业务功能。
- **Experimental (`v10_*` / `correction_*`)**：默认关闭的自动纠错封存实验模块，与生产默认执行路径物理隔离。

## 4. 机器强制执行的架构不变量

运行以下命令可即时核验全部架构红线：

```powershell
.\scripts\g-drive-env.ps1
.\.venv\Scripts\python.exe scripts\architecture_audit.py --strict
```

审计检查项包括：
1. **100% 模块归属覆盖**：`src/omniharness/` 中不允许存在未登记归属的新孤儿模块；
2. **评测只读单向性**：`eval` 域模块严禁反向导入 `interfaces`（`api` / `cli` / `mcp_server`）或写调度器状态；
3. **验证层只读隔离**：`verify` 域模块严禁导入 `worker` 调度入口；
4. **7 域外观可导入性**：7 个领域子包全部无循环导入、无模块名遮蔽；
5. **冻结基线零漂移**：4 个 `2026-11-28.1` 冻结文件 SHA256 100% 匹配。
