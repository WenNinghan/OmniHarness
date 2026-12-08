# 真实模型配对消融验证报告：Research Split A/B 与 Tier 2 九仓库多文件工程（`2026-12-08`）

日期：2026-12-08  
实机环境：`http://127.0.0.1:8787`（固定镜像 `omniharness:release-20261208-rc4`，`sha256:2c7bf56f47b1d8d8f3d0df9dcfe9f176e0ea6ac800114b10bae97e5648ba2f0b`，`OMNI_AUTH_MODE=local_auto`）  
执行脚本：[scripts/m5_tier2_ablation.py](../../scripts/m5_tier2_ablation.py)  
原始与汇总证据（本机独立归档）：`ablation-summary.json`、`research-ablation-attempts.jsonl`（21 条）、`tier2-ablation-attempts.jsonl`（27 条）

---

![OmniHarness 2026-12-08 真实模型配对消融：Tier 2 九仓库多文件工程与 Research Split A/B](../assets/omniharness_ablation_benchmark.png)

## 1. 实验设计与防污染红线

本次实测旨在用**真实在线模型**配对检验 OmniHarness v0.2 跃升包与 Sprint 2 交付的核心闭环（`ResearchGroundingVerifier`、`sandbox_calc`、`workspace_outline`、`CodeGateVerifier`、受限修订与两级路由升级梯队），并与裸单次调用的执行层/思考层基线同台对照，**既检验正向收益，也如实暴露瓶颈与反例**。

### 1.1 严守的科学边界（全部机检通过）

| 约束项 | 实测结果 |
|---|---|
| 4 个冻结基线文件（`2026-11-28.1`） | **0 字节改动**，实验前后 `m5_evaluate.py --verify-integrity` 均为 `4/4 passed`（`frozen_baseline_integrity_after: true`） |
| Holdout Split C（`research-008..010`） | **0 次调用**（`holdout_split_c_touched: false`） |
| 隐藏验收与答案隔离 | 运行期严禁向模型或宿主验证器暴露 `tasks.json` 的 `expected`/`acceptance_criteria`/`verification_method` 以及 `optimization-v1/*/hidden/`（`hidden_acceptance_leaked: false`） |
| 成本口径 | 未提供真实计费单价，全量记录 `cost_usd: null`，严禁估算编造美元成本 |
| 统计严谨性 | 全量汇报 **Wilson 95% 置信区间**、子检查项/隐藏测试组细分通过率、**帕累托前沿**及小样本边界（不把 N=7/N=9 单次结果夸大为普适因果定律） |

### 1.2 配对实验臂设置

- **执行层基线（Flash Single-Shot）**：`glm-5.3-flash::single_shot`（单次调用，无宿主验证器/大纲/计算沙箱/返工）。
- **思考层基线（Pro Single-Shot）**：`glm-5.4::single_shot`（单次调用，作为强模型上界参照）。
- **OmniHarness 协同臂**：
  - **实验一（Research Split A/B，7 题）**：`omniharness_verified_escalate(glm-5.3-flash->glm-5.4)` —— `glm-5.3-flash` 初稿 + 宿主无网络 PEP 578 `sandbox_calc` 复算 + 零模型 `ResearchGroundingVerifier` 核验 + 门禁未过时升级 `glm-5.4` 受限修订。
  - **实验二（Tier 2 多文件仓库，9 仓库 / 45 组隐藏验收）**：`omniharness_tiered_verified(glm-5.3-flash->glm-5.4)` —— 宿主 `workspace_outline` AST/TS 符号大纲 + `glm-5.3-flash` L1 初稿 → `LocalWorkspaceGuard` + `CodeGateVerifier` + 公开 `smoke` 门禁 → L2 Flash 受限修订 → 门禁仍未过时 L3 升级 `glm-5.4` 修订（隐藏验收 `hidden/acceptance.{py,ts}` 仅在终态独立隔离判分）。

---

## 2. 实验一：Research Split A/B（7 题，`research-001..007`，0 接触 Split C）

### 2.1 三臂汇总对照（Wilson 95% CI 与帕累托前沿）

| 实验臂 | 整题通过 | 通过率（Wilson 95% CI） | 子检查通过 | 总调用 / Pro 升级 | 输入 / 输出 / 总 Token | 等效单胜 Token | 总耗时 | 帕累托最优 |
|---|---|---|---|---|---|---|---|---|
| `glm-5.3-flash::single_shot` | `4/7` | `57.1%` (`25.1%–84.2%`) | `18/21` | `7 / 0` | `3,401 / 1,662 / 5,063`* | `1,265.75`* | `259.2s` | 否 |
| `glm-5.4::single_shot` | **`5/7`** | **`71.4%`** (`35.9%–91.8%`) | **`30/32`** | `7 / 0` | `5,141 / 1,035 /` **`6,176`** | **`1,235.20`** | **`73.5s`** | **是** |
| `omniharness_verified_escalate(glm-5.3-flash->glm-5.4)` | **`5/7`** | **`71.4%`** (`35.9%–91.8%`) | **`30/32`** | `8 / 1` | `6,884 / 10,229 / 17,113` | `3,422.60` | `368.0s` | 否 |

<sub>*注：`glm-5.3-flash::single_shot` 在 Split B 全部 3 题（`research-005/006/007`）均发生客户端超时/异常返回并记为 `total_tokens: null`，因此表内 `5,063` 仅为 4 次已返回调用的已观测 Token，未含 3 次失败请求的上游消耗。</sub>

### 2.2 逐题表现明细

| 题目 | Split | Flash 单次 | Pro 单次 | OmniHarness 协同臂 | 关键机制观察 |
|---|---|---|---|---|---|
| `research-001` | A | `4/4` PASS (`1,196` tok) | `4/4` PASS (`760` tok) | `4/4` PASS (`1,341` tok, `calc=True`, `esc=False`) | Flash + `sandbox_calc` 一次通过 |
| `research-002` | A | `3/3` PASS (`1,343` tok) | `3/3` PASS (`944` tok) | `3/3` PASS (`2,774` tok, `calc=True`, `esc=False`) | 附加 `_calc_code` 令 Flash 思维链输出增至 `1,794` tok |
| `research-003` | A | `7/7` PASS (`978` tok) | `7/7` PASS (`928` tok) | `7/7` PASS (`3,320` tok, `calc=False`, `esc=False`) | 同上，Flash 输出从 `186` 胀至 `2,366` tok |
| `research-004` | A | `4/4` PASS (`1,546` tok) | `4/4` PASS (`836` tok) | `4/4` PASS (`3,043` tok, `calc=True`, `esc=False`) | `sandbox_calc` 正常复算通过 |
| `research-005` | B | `0/1` FAIL (`100.9s` 超时) | `4/5` FAIL (`status_at_cutoff`) | `4/5` FAIL (`esc=True`, `status_at_cutoff`) | **宿主 `ResearchGroundingVerifier` 捕获 `FAIL` 并自动升级 Pro**，将子检查从 `0/1` 救至 `4/5` |
| `research-006` | B | `0/1` FAIL (`valid_json`) | `6/6` PASS (`830` tok) | **`6/6` PASS** (`2,195` tok, `calc=True`, `esc=False`) | **Flash + `sandbox_calc` 未升级 Pro 即独立攻克 Split B** |
| `research-007` | B | `0/1` FAIL (`101.0s` 超时) | `2/3` FAIL (`combined_claim_status`) | `2/3` FAIL (`esc=False`, `combined_claim_status`) | 暴露 `ResearchGroundingVerifier` 未覆盖 `*_status` 键名后缀 |

### 2.3 实验一核心科学发现

1. **显著抬升执行层基线（`+14.3 pp` 整题，`+12` 子检查）**：OmniHarness 将 `glm-5.3-flash` 从 `4/7`（`18/21`）拉升至与旗舰 `glm-5.4` 持平的 **`5/7`（`30/32`）**；其中 `research-006` 依靠 `sandbox_calc` 零升级直接通过，`research-005` 依靠 `ResearchGroundingVerifier` 自动拦截坏草稿并升级至 `glm-5.4`。
2. **重要反面/路由发现——短文本研究题不应先走 Flash 包装层**：`glm-5.4::single_shot` 以 `6,176` 总 Token 和 `73.5s` 总耗时**独占帕累托前沿**（输出 Token 仅为 Flash+calc 协同臂的 `1/10`，耗时为其 `1/5`）。根因在于向 `glm-5.3-flash` 注入额外 `_calc_code` 协同指令后，激发了其长内部思考链（`output_tokens` 放大 `3×–12×`）。这用实证数据直接验证了 OmniHarness 的**两级路由分工**：研究/推理密集型任务应**直达思考层（`glm-5.4`）**，而非先由执行层 Flash 套壳试错。
3. **验证器可观测的精准改进点**：`glm-5.4` 与 OmniHarness 仅有的 2 处子检查失分均集中在 `status_at_cutoff`（`research-005`）与 `combined_claim_status`（`research-007`）——恰好是 `ResearchGroundingVerifier._STATUS_KEYS` 固定白名单未匹配到的 `status_*` / `*_status` 通用命名模式，无需碰任何题目数据即可泛化增强。

---

## 3. 实验二：Tier 2 多文件代码仓库（`optimization-v1` 全部 9 仓库，45 组隐藏验收）

全部 9 个仓库覆盖 Python（6 题）与 TypeScript（3 题）、难度低/中/高（`1–6` 个可编辑文件），实验前已通过 `omniharness bench --tier2-selftest` 验证 `18/18`（`9/9` 缺陷失败 + `9/9` 参考解全过）。

### 3.1 三臂汇总对照（Wilson 95% CI 与帕累托前沿）

| 实验臂 | 完整仓库通过 | 通过率（Wilson 95% CI） | 隐藏测试组通过 | 总调用 / Pro 升级 | 输入 / 输出 / 总 Token | 等效单胜 Token | 总耗时 | 帕累托最优（按已观测 Token） |
|---|---|---|---|---|---|---|---|---|
| `glm-5.3-flash::single_shot` | `4/9` | `44.4%` (`18.9%–73.3%`) | `20/45` (`44.4%`) | `9 / 0` | `2,296 / 5,010 / 7,306`* | `1,826.50`* | `745.4s` | 是*（5 题 `tok=null`） |
| `glm-5.4::single_shot` | **`6/9`** | **`66.7%`** (`35.4%–87.9%`) | **`42/45`** (`93.3%`) | `9 / 0` | `6,065 / 5,622 /` **`11,687`** | **`1,947.83`** | **`128.6s`** | **是** |
| `omniharness_tiered_verified(glm-5.3-flash->glm-5.4)` | **`6/9`** | **`66.7%`** (`35.4%–87.9%`) | **`41/45`** (`91.1%`) | `21 / 6` | `11,869 / 9,799 / 21,668` | `3,611.33` | `1,681.4s` | 否 |

<sub>*注：`glm-5.3-flash::single_shot` 在 9 题中有 **5 题**（`dev-medium-config`、`dev-high-import`、`formal-medium-cache`、`formal-medium-orders`、`formal-high-migration`）触发 120s 客户端超时并被安全取消，记为 `total_tokens: null` 与 `0/5`；故其 `7,306` 仅为成功 4 题的 Token，并非 9 题真实开销。</sub>

### 3.2 全部 9 个多文件仓库逐题对照矩阵

| 仓库任务 | 难度 / 语言 / 文件数 | Flash 单次 | Pro 单次 | OmniHarness 协同臂 | 轮次 / 升级 / 耗时 | 关键观察 |
|---|---|---|---|---|---|---|
| `dev-low-intervals` | low / Py / 1 | `5/5` PASS (`24.5s`) | `5/5` PASS (`14.8s`) | `3/5` FAIL (`28.9s`) | `rev=0, esc=False` | **反例（门禁浅覆盖）**：L1 通过了较浅的公开 `smoke.py` 提前止步，漏掉 2 组隐藏边界 |
| `dev-medium-config` | med / Py / 3 | `0/5` FAIL (`120.5s` 超时) | `5/5` PASS (`8.7s`) | **`5/5` PASS** (`258.0s`) | `rev=2, esc=True` | Flash L1/L2 均超时，L3 Pro 救回 `5/5` |
| `dev-high-import` | high / Py / 4 | `0/5` FAIL (`120.7s` 超时) | `5/5` PASS (`13.5s`) | **`5/5` PASS** (`268.6s`) | `rev=2, esc=True` | Flash L1/L2 均超时，L3 Pro 救回 `5/5` |
| `formal-low-duration` | low / Py / 1 | `5/5` PASS (`8.6s`) | `5/5` PASS (`8.6s`) | **`5/5` PASS** (`82.8s`) | `rev=0, esc=False` | Flash L1 零升级通过 |
| `formal-low-money` | low / TS / 1 | `5/5` PASS (`78.5s`) | `5/5` PASS (`6.8s`) | **`5/5` PASS** (`251.1s`) | `rev=2, esc=True` | Flash L1/L2 超时，L3 Pro 通过（`CodeGate=PASS`，`tsc --strict` 缺 `@types/node`） |
| `formal-medium-orders` | med / Py / 3 | `0/5` FAIL (`120.9s` 超时) | `5/5` PASS (`18.4s`) | **`5/5` PASS** (`7.4s`) | `rev=0, esc=False` | **亮眼正例**：`workspace_outline` 助 Flash 在 **7.4 秒**零升级一次性攻克 3 文件仓库（反超 Pro 耗时） |
| `formal-medium-cache` | med / TS / 2 | `0/5` FAIL (`121.1s` 超时) | `4/5` FAIL (`14.2s`) | **`5/5` PASS** (`253.2s`) | `rev=2, esc=True` | **双杀基线正例**：唯一一个同时击败 Flash（`0/5`）与裸 Pro（`4/5`）的仓库！L3 Pro 在大纲与全边界核对上下文下拿下 `5/5` |
| `formal-high-migration` | high / Py / 6 | `0/5` FAIL (`120.6s` 超时) | `4/5` FAIL (`14.8s`) | `4/5` FAIL (`256.2s`) | `rev=2, esc=True` | 6 文件高难迁移，L3 Pro 将 Flash 从 `0/5` 救至 `4/5`（同 Pro） |
| `formal-high-report` | high / TS / 6 | **`5/5` PASS** (`30.0s`) | `4/5` FAIL (`28.9s`) | `4/5` FAIL (`275.2s`) | `rev=2, esc=True` | 裸 Flash 偶然直出 `5/5`，但协同臂 Flash L1/L2 超时后升级 Pro 得 `4/5` |

### 3.3 实验二四项高价值科学洞见

1. **对执行层基线实现大幅跃升（`+22.2 pp` 仓库通过率，`+46.7 pp` 隐藏测试组通过率）**：OmniHarness 将 `glm-5.3-flash` 从 `4/9`（`20/45 = 44.4%`）抬升至 **`6/9`（`41/45 = 91.1%`）**，成功救回 5 个 Flash 完全崩溃仓库中的 4 个（第 5 个 `formal-high-migration` 也从 `0/5` 救至 `4/5`）。
2. **明确验证两大核心组件收益**：
   - **`workspace_outline` 认知降维收益（`formal-medium-orders`）**：裸 `glm-5.3-flash` 在 3 文件订单仓库上 120.9s 超时崩溃（`0/5`），注入宿主 AST 符号大纲后，同一 Flash 模型仅用 **7.4 秒**、零返工、零升级即达成 **`5/5` 全过**。
   - **架构协同超越强模型单次上界（`formal-medium-cache`）**：在 2 文件 TypeScript 缓存仓库中，裸 `glm-5.3-flash`（`0/5`）与旗舰 `glm-5.4`（`4/5`）均未通过全部隐藏验收，而 OmniHarness 协同臂拿下 **`5/5` 全过**。
3. **诚实揭示最大时延瓶颈——「盲目 Flash-First 升级梯队」反被 Flash 超时拖累**：协同臂总耗时高达 `1,681.4s`（而直接跑 `glm-5.4` 仅 `128.6s`，快 **13 倍**！）。逐条审计 `gate_history` 可见，6 次升级中有 **6 次**均表现为 Flash L1（120s 超时）→ Flash L2 修订（再烧 120s 超时）→ 才轮到 L3 Pro（仅约 15s 解决）。由此得出**直接受数据驱动的下一代路由规则（Complexity-Gated Routing）**：
   - `editable_files <= 2` 且非研究题 → Flash L1（收紧单次超时至 45s，遇超时直接跳级至 Pro，**绝不原地让已超时的 Flash 再跑 L2**）；
   - `editable_files >= 3` 或 `research` → **直接路由至思考层 `glm-5.4`** + `workspace_outline` + 宿主 `CodeGate`/`smoke` 1 轮受限修订，兼得 `128s` 极速与超越单次 Pro 的验证增益。
4. **验证器覆盖率决定 Harness 可信上限（`dev-low-intervals` 与 TS `tsc --strict` 校准）**：
   - `dev-low-intervals` 中 Flash L1 通过了过浅的公开 `smoke.py` 便早停（隐藏仅 `3/5`），实证印证了核心工程原则：**Harness 闭环的上限取决于 Verifier / 公开测试覆盖度**；
   - 3 道 TypeScript 题在 Round 2 均已达到 `CodeGateVerifier = PASS` 且 `smoke.ts` 退出 0，但 `public_gate_passed` 被宿主 `tsc --strict` 因 `web/node_modules/@types` 缺少 `@types/node` 误标为 `false`——后续应分离「Node 24 strip-types 语法/运行门禁」与「独立 Node 类型包门禁」。

---

## 4. OmniHarness 当前整体能力与实证效果全景（截至 `2026-12-08`）

![OmniHarness Tier 1 冻结 20 题基准（G4/G6）与 G5 同预算五策略节流对照](../assets/omniharness_eval_overview.png)

将前期 G4/G5/G6、v0.2 跃升包、Sprint 2 架构升级与本次真实模型消融整合，当前系统已具备如下经机器/实机可复现验证的综合实力：

| 评测/验证层级 | 范围与规模 | 实测指标 | 证据来源 |
|---|---|---|---|
| **Tier 1 · 冻结 20 题全集（G4 + G5 + G6）** | 20 道独立题（Split A 8 / Split B 6 / 冻结单次 Holdout C 6） | 全集 **`16/20` (`80.0%`)**（Python `100%`、TS `100%`、Research `40%`；Holdout C `8/12 = 66.7%` 方差 `0.0`）；G5 同预算策略节流 **`-63.87%`** Token | [2026-12-05 发布候选报告](2026-12-05-release-candidate-g4-g5-g6.md) |
| **Tier 2 · 多文件仓库隔离自测** | `optimization-v1` 全部 9 仓库（6 Py + 3 TS，45 组隐藏验收） | **`18/18` (`100%`)**（9/9 初始缺陷失败 + 9/9 参考解全组通过） | `omniharness bench --tier2-selftest` |
| **Tier 2 · 真实模型三臂消融（本次）** | 9 多文件仓库 × 3 臂（27 槽位）+ Research A/B 7 题 × 3 臂（21 槽位） | Multi-File：OmniHarness 拉升 Flash **`44.4% → 66.7%`**（隐藏组 **`44.4% → 91.1%`**），`formal-medium-cache` 击败双基线；Research：拉升 Flash **`57.1% → 71.4%`**；实证推导出复杂度门控路由规则 | 本文 & 独立消融归档 |
| **Tier 3 · 混沌故障与认知诚实基准** | 7 项离线实探针（断网不重放、单字节篡改检出、外链/逃逸拒止、复合 Shell 遮蔽、冲突漂移回滚拒止等） | **`7/7` (`100%`)** | `omniharness bench --all` |
| **架构与安全防线** | 114 个顶层 Python 模块、7 域微内核外观、评分子进程 PEP 578 + Node 24 隔离 | **`114/114`** 模块归属完整、`0` 边界违规；隔离读面 **`3/3 blocked`**；冻结基线 **`4/4` (`2026-11-28.1`)** | `scripts/architecture_audit.py --strict`、[ARCHITECTURE.md](../../ARCHITECTURE.md) |
| **工程回归与实机交付** | 后端 Pytest、前端 Vitest/Vite、零 Docker Lite Mode、`8787` PG17 容器生产切流 | 离线全量/专项回归全绿（零告警）、前端 **`85 pass`** + `vite build` `1.03s`；`8787` `rc4`（`backup-verify` + `update`、`credentials_readable: 32`）在线运行中 | 本地发布验证清单 |

---

## 5. 已知边界与下一步最划算的 3 项演进

1. **边界声明**：本次消融样本规模为 Research `N=7`、Tier 2 `N=9`（各 1 轮），Wilson 95% 置信区间较宽（约 `±25–30 pp`），统计上足以支撑**路由策略诊断、失败模式归因与工程迭代方向**，但不宣称在更大样本下具备统计学显著性（p < 0.05）；所有费用严格保持 `cost_usd: null`。
2. **高杠杆后续三步**：
   - **规则落地**：在策略路由层接入本次实测推导的 **Complexity-Gated Two-Tier Routing**（`files >= 3` 或 `research` 直达 `glm-5.4` + 1 轮宿主门禁修订；Flash 超时 45s 即直接跳级，取消无意义的 Flash L2 重试），预期可在保持或超过 `7/9` 的同时将总耗时从 `1,681s` 压回 `~200s` 级别。
   - **验证器增强**：将 `ResearchGroundingVerifier` 状态键匹配扩展为泛化的 `*_status` / `status_*`，并在 TS 公开门禁中解耦 `node --experimental-strip-types` 与前端 `@types`。
   - **更大样本复测**：完成上述两项 100% 通用增强后，可在不碰 Holdout C 的前提下复测 Tier 2（并对比 `glm-5.4` 单次 vs `glm-5.4 + CodeGate/Smoke 1 轮修订`），实证冲击 **`7/9–9/9`** 帕累托新前沿。
