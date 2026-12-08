# 发布候选验证记录：通用执行契约优化、G5 只读策略参谋与 G6 单次冻结 Holdout Split C（`omniharness-rc1-20261205`）

日期：2026-12-05
适用范围：OmniHarness G4 二十题完整实测证据、G5 同预算只读策略参谋与可查询指标、G6 冻结候选单次 Holdout Split C 泛化验证，以及本地容器化发布候选镜像验真。

## 1. 核心交付内容

1. **通用候选执行契约（[eval_candidate.py](../../src/omniharness/eval_candidate.py)、[m5_evaluate.py](../../scripts/m5_evaluate.py)）**：
   - 新增显式只读契约开关 `--candidate-profile baseline|omniharness-rc1`（默认保持 `baseline` 逐字不变），对 `omniharness-rc1` 计算并落盘不可伪造的 `candidate_profile_sha256` 摘要。
   - **严格防泄题防火墙**：严禁读取 `expected`、`acceptance_criteria` 与 `verification_method`，仅在冻结输入模板上追加完全任务无关的通用规范：研究场景对齐系统枚举（`PASS` / `UNVERIFIED` / `DISPUTED` / `FAIL` / `BLOCKED`）、未证实/冲突数值保留 `null`、`cutoff` 时间截断隔离及精简实体标识；代码场景要求保持签名兼容、精确十进制/边界处理及简短思维防 Token 失控约束。
   - 将执行底座模型 `glm-5.3-flash` 的 `max_output_tokens` 收紧至 `16384` 并立即重测 `tools` 探针确认 `supported`。

2. **G5 只读策略参谋与指标评估器（[strategy_advisor.py](../../src/omniharness/strategy_advisor.py)、[m5_strategy_compare.py](../../scripts/m5_strategy_compare.py)、[system_overview.py](../../src/omniharness/system_overview.py)、[SystemOverview.tsx](../../web/src/components/SystemOverview.tsx)）**：
   - **严守只读红线与 C 集防火墙**：绝不自动修改默认模型或阶段绑定（`read_only: true`, `auto_applied: false`, `mutates_scheduler: false`），强制过滤一切 `split == "C"` 记录并输出 `excluded_holdout_c_records`。
   - **G5 四项可查询指标**：`avg_tokens_per_succeeded_task`（含成功均耗 `passed_only_mean_tokens` 与等效单胜总耗 `effective_tokens_per_success`）、`total_duration_seconds`、`repeat_trial_rate`（及失败重试率）与 `invalid_action_ratio`（含数据库 `ToolOperation` 非终态/错误比率）。
   - **同预算五策略对照**：在严格相同的 Split B 槽位预算（12 次调用，`same_budget_enforced: true`）下对比 `Baseline`、`普通历史记忆（History Memory）`、`固定规则（Fixed Rule）`、`在线 UCB1` 与 `结构化策略记忆（Policy Memory）`。
   - **只读服务端点与黑白科技感观测台**：新增认证接口 `GET /api/v1/system/advisor`，前端「系统与评测观测台」新增「G5 只读策略参谋与同预算对照」区块，严格不含本机路径、模型密钥、私有端点 URL 或评测答案原文。

## 2. 真实模型二十题评测汇总（`cost_usd: null`）

> 全部评测在开启 `--require-integrity`（4/4 冻结文件 `2026-11-28.1` SHA256 一致）与运行时子进程预防性隔离下执行；模型单价未知部分费用均严格保持 `null`。

### 2.1 Split A（开发集，8 题 × 1 次）与 Split B（验证集，6 题 × 2 次 = 12 次）配对对照

| 实验臂（模型 :: 契约） | Split A 通过 | Split A Token（入 / 出） | Split B（r=2）通过 | Split B 方差均值 | Split B Token（入 / 出） | A+B 综合通过 |
|---|---|---|---|---|---|---|
| `glm-5.3-flash :: baseline` | `4/8` (`50.0%`) | `1,829 / 102,999` | `8/12` (`66.7%`) | `0.0` | `2,852 / 2,238` | `12/20` (`60.0%`) |
| `glm-5.3-flash :: omniharness-rc1` | **`8/8` (`100.0%`)** | `4,261 / 1,283` | `8/12` (`66.7%`) | `0.0` | `6,500 / 2,061` | **`16/20` (`80.0%`)** |
| `deepseek-v4.1-flash :: baseline` | `4/8` (`50.0%`) | `2,068 / 23,492` | `8/12` (`66.7%`) | `0.0` | `3,202 / 20,495` | `12/20` (`60.0%`) |
| `deepseek-v4.1-flash :: omniharness-rc1` | `6/8` (`75.0%`) | `4,132 / 15,277` | `8/12` (`66.7%`) | `0.0` | `6,348 / 38,670` | `14/20` (`70.0%`) |
| `qwen3.8-flash :: baseline` | — | — | `1/6` (`16.7%`, r=1, 3 题 90s 超时) | — | `3,004 / 1,470`（已上报） | — |

### 2.2 G5 同预算五策略对照（Split B · 严格 12 次调用预算 · 不含 C 集）

共归档去敏 Split A/B 实测记录 `86` 条（`excluded_holdout_c_records = 12`）。各策略在完全相同的 12 槽位预算下表现如下：

| 策略 | 调用数 | 通过 | 总 Token | 等效单胜 Token | 相比 Baseline 节流 | 总耗时 | 无效比率 |
|---|---|---|---|---|---|---|---|
| `Baseline` (`deepseek-v4.1-flash::baseline`) | `12` | `8/12` (`66.7%`) | `23,697` | `2,962.12` | `0.0%` | `150.5s` | `0.0%` |
| `Fixed Rule` | `12` | `8/12` (`66.7%`) | `19,729` | `2,466.12` | 省 `16.7%` | `106.5s` | `0.0%` |
| `UCB1 (c=0.5)` | `12` | `8/12` (`66.7%`) | `21,047` | `2,630.88` | 省 `11.2%` | `144.3s` | `0.0%` |
| `History Memory` | `12` | `8/12` (`66.7%`) | **`8,561`** | **`1,070.12`** | **省 `63.9%`** | **`66.2s`** | `0.0%` |
| `Policy Memory` | `12` | `8/12` (`66.7%`) | **`8,561`** | **`1,070.12`** | **省 `63.9%`** | **`66.2s`** | `0.0%` |

**诚实结论**：在 6 题（r=2）的 Split B 预算内，`Policy Memory` 与 `History Memory` 凭借 A 集选出的 `glm-5.3-flash::omniharness-rc1` 在保持同等 `66.7%` 准确率的同时节省了 **63.87%** 等效成功 Token（并显著优于必须消耗冷启动探索槽位的 `UCB1`）；策略选型并不能单独抬高 B 集研究题准确率上限，遵循协议边界不将其宣称为因果结论。

### 2.3 G6 冻结候选单次 Holdout Split C（6 题 × 2 次 = 12 次，零回灌）

在 Split A/B 与 G5 全部收敛并写入冻结清单 `omniharness-rc1-20261205` 后，单次解锁执行 `glm-5.3-flash`（`16384` 上限）Holdout Split C：

- **Split C 实测**：**`8/12` 通过（`66.7%`）**，`repeat_variance.mean = 0.0`，消耗 `6,394` input / `6,540` output tokens（`12,934` total）：
  - 代码泛化：**`6/6`（`100.0%`）**（`python` `2/2`，`typescript` `4/4`），无一例失控截断或超时；
  - 研究泛化：`2/6`（`33.3%`），按协议冻结边界原样留档，不回灌修改任何提示或代码。
- **全二十题（`omniharness-rc1-20261205`）覆盖总计**：`20/20` 独立题目全部完成真实模型评测（共 `32` 次试图：`24/32 = 75.0%`；按 20 道独立题计 **`16/20 = 80.0%`**；Python `100%`、TypeScript `100%`、Research `40%`），零超时、零重复方差失稳。

## 3. 已知边界

1. 研究题型在独立未知文本与跨文档复杂矛盾场景下（Split B / C 各 `33.3%`）仍受限于单次对话推理深度与纯通用格式规范上限；启用多阶段 Think / Execute / Review 编排与工作区沙箱对研究与复杂工程的增益有待后续专项对照评测。
2. 费用字段严格保持 `cost_usd: null`，不作估算入账。
3. 本机环境为受控本地桌面部署与 WSL 容器，尚未代表公网多租户云发行。
