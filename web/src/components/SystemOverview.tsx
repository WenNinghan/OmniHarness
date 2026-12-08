import { useCallback, useEffect, useState } from 'react'
import { Activity, Compass, Database, LoaderCircle, Plug, RefreshCw, ShieldCheck } from 'lucide-react'
import { api } from '../lib/api.ts'
import type { EvalIsolationCheckResult, StrategyAdvisorReport, SystemOverview as SystemOverviewData } from '../lib/types.ts'
import {
  formatDurationSeconds,
  formatRatioPercent,
  formatTokenTotal,
  policyLabel,
  summarizeAdvisorGovernance,
  summarizeEvalReadiness,
} from '../lib/system-overview.ts'
import { Badge, Button } from './ui.tsx'
import { formatWilsonCi95 } from '../lib/receipt-summary.ts'

export function SystemOverview({ notify }: { notify: (text: string, error?: boolean) => void }) {
  const [data, setData] = useState<SystemOverviewData | null>(null)
  const [advisor, setAdvisor] = useState<StrategyAdvisorReport | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [probeBusy, setProbeBusy] = useState(false)
  const [probeResult, setProbeResult] = useState<EvalIsolationCheckResult | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [overviewData, advisorData] = await Promise.all([
        api.systemOverview(),
        api.systemAdvisor().catch(() => null),
      ])
      setData(overviewData)
      setAdvisor(advisorData)
    } catch (reason) {
      const msg = reason instanceof Error ? reason.message : '系统状态加载失败'
      setError(msg)
      notify(msg, true)
    } finally {
      setLoading(false)
    }
  }, [notify])

  useEffect(() => { void load() }, [load])

  async function runIsolationCheck() {
    setProbeBusy(true)
    try {
      const result = await api.evalIsolationCheck()
      setProbeResult(result)
      if (result.isolation_probe.private_data_reachable === false) {
        notify('子进程隔离自检通过：宿主私有目标已被全部阻断。')
      } else {
        notify('子进程隔离自检未达到预期阻断，请查看检查明细。', true)
      }
    } catch (reason) {
      notify(reason instanceof Error ? reason.message : '子进程隔离自检失败', true)
    } finally {
      setProbeBusy(false)
    }
  }

  const readiness = data ? summarizeEvalReadiness(data, probeResult) : null
  const integrity = probeResult?.integrity ?? data?.evaluation.integrity
  const advisorGovernance = advisor ? summarizeAdvisorGovernance(advisor) : null

  return <main className="orch-page">
    <div className="orch-heading">
      <div>
        <span className="eyebrow">OBSERVATORY / RUNTIME &amp; EVALUATION</span>
        <h1>系统与评测观测台</h1>
        <p>只读汇总本机运行时策略、持久任务与资源遥测、扩展插件以及 G4 评测基线与子进程隔离状态；此页面不触发任何付费模型调用，也不自动变更调度策略。</p>
      </div>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
        <span className="orch-version">{data ? `${data.runtime.version} · ${data.runtime.stage}` : 'OBSERVATORY'}</span>
        <Button size="small" onClick={() => void load()} busy={loading}><RefreshCw size={13} />刷新</Button>
      </div>
    </div>

    {loading && !data ? <div className="orch-loading"><LoaderCircle size={18} className="spin" />正在读取系统状态…</div> : error && !data ? <div className="notice notice-error" role="alert">{error}</div> : data && readiness && integrity && <>
      <section className="orch-section">
        <div className="orch-section-head"><Activity size={15} /><h2>运行时与安全策略</h2><span className="orch-meta">只读映射服务端配置</span></div>
        <div className="orch-grid">
          <article className="orch-card">
            <div className="orch-card-head"><div><span className="orch-card-role">ENGINE</span><h3>数据库与 Agent 就绪</h3></div><Badge tone={data.runtime.agent_available ? 'green' : 'neutral'}>{data.runtime.agent_available ? 'Agent 就绪' : '仅聊天'}</Badge></div>
            <p>后端数据库方言：<code>{data.runtime.database_dialect}</code> · 受控工作区工具：{data.runtime.tools_enabled ? '已启用' : '未启用'}{data.runtime.isolation_tier ? <> · 隔离级别：<code>{data.runtime.isolation_tier}</code></> : null}</p>
            <p className="detail-hint" style={{ marginTop: 8 }}>工作流版本：{data.runtime.stage_workflow_version} / 工作区 {data.runtime.workspace_workflow_version}</p>
          </article>
          <article className="orch-card">
            <div className="orch-card-head"><div><span className="orch-card-role">POLICIES</span><h3>审查与修订策略</h3></div><Badge tone="neutral">只读状态</Badge></div>
            <p>后置审查失败：{policyLabel(data.runtime.review_failure_policy, 'failure')}</p>
            <p style={{ marginTop: 6 }}>自动修订闭环：{policyLabel(data.runtime.review_revision_policy, 'revision')}</p>
          </article>
          <article className="orch-card">
            <div className="orch-card-head"><div><span className="orch-card-role">HOST BINDING</span><h3>本机身份自动绑定</h3></div><Badge tone={data.runtime.auto_bound !== false ? 'green' : 'neutral'}>{data.runtime.auto_bound !== false ? '免配对直连' : '配对码模式'}</Badge></div>
            <p>绑定电脑：<code>{data.runtime.bound_host || '本机'}</code> · 实例指纹：<code>{data.runtime.binding_id || 'local'}</code></p>
            <p className="detail-hint" style={{ marginTop: 8 }}>默认自动绑定当前部署电脑（127.0.0.1 / localhost），打开即用无需配对码，同时保持同源与跨站请求拦截。</p>
          </article>
        </div>
      </section>

      <section className="orch-section">
        <div className="orch-section-head"><Database size={15} /><h2>任务与资源遥测</h2><span className="orch-meta">来自本机持久数据库实时统计</span></div>
        <div className="orch-grid">
          <article className="orch-card">
            <div className="orch-card-head"><div><span className="orch-card-role">RUNS</span><h3>会话与任务总览</h3></div><Badge tone={data.telemetry.uncertain_tool_operations > 0 ? 'red' : 'neutral'}>{data.telemetry.uncertain_tool_operations > 0 ? `待核对工具 ${data.telemetry.uncertain_tool_operations}` : '无待核对工具'}</Badge></div>
            <div className="usage-grid" style={{ marginTop: 10 }}>
              <div><span>对话总数</span><strong>{data.telemetry.conversations_total}</strong></div>
              <div><span>运行总计 / Agent</span><strong>{data.telemetry.runs_total} / {data.telemetry.agent_runs_total}</strong></div>
              <div><span>启用模型</span><strong>{data.telemetry.models_enabled} / {data.telemetry.models_total}</strong></div>
              <div><span>启用工作区</span><strong>{data.telemetry.workspaces_enabled} / {data.telemetry.workspaces_total}</strong></div>
            </div>
            <p className="detail-hint" style={{ marginTop: 10 }}>状态分布：{Object.keys(data.telemetry.runs_by_status).length ? Object.entries(data.telemetry.runs_by_status).map(([k, v]) => `${k}=${v}`).join(' · ') : '暂无运行记录'}</p>
          </article>
          <article className="orch-card">
            <div className="orch-card-head"><div><span className="orch-card-role">USAGE</span><h3>已观测 Token 合计</h3></div><Badge tone="neutral">{`${data.telemetry.token_totals.observed_runs_with_usage} 条上报`}</Badge></div>
            <div className="usage-grid" style={{ marginTop: 10 }}>
              <div><span>累计输入 Token</span><strong>{formatTokenTotal(data.telemetry.token_totals.input_tokens)}</strong></div>
              <div><span>累计输出 Token</span><strong>{formatTokenTotal(data.telemetry.token_totals.output_tokens)}</strong></div>
            </div>
            <p className="detail-hint" style={{ marginTop: 10 }}>仅汇总供应商实际返回的整数 Token；缺失字段与费用保持未知，不作估算。</p>
          </article>
        </div>
      </section>

      <section className="orch-section">
        <div className="orch-section-head">
          <ShieldCheck size={15} /><h2>G4 评测基线与子进程预防性隔离</h2>
          <Badge tone={readiness.integrityOk ? 'green' : 'red'}>{readiness.integrityLabel}</Badge>
          {readiness.isolationEnforced !== null && <Badge tone={readiness.isolationEnforced ? 'green' : 'red'}>{readiness.isolationLabel}</Badge>}
        </div>
        <div className="orch-grid">
          <article className="orch-card">
            <div className="orch-card-head"><div><span className="orch-card-role">FROZEN DATASET</span><h3>固定 20 题与 SHA256 基线</h3></div><Badge tone="neutral">{`v${integrity.baseline_version}`}</Badge></div>
            <p>数据集：<code>{data.evaluation.dataset.dataset_id}</code>（{data.evaluation.dataset.total_tasks} 题：A {data.evaluation.dataset.splits.A ?? 0} / B {data.evaluation.dataset.splits.B ?? 0} / C {data.evaluation.dataset.splits.C ?? 0}；研究 {data.evaluation.dataset.categories.research} · Python {data.evaluation.dataset.categories.python} · TS {data.evaluation.dataset.categories.typescript}）</p>
            <p className="detail-hint" style={{ marginTop: 8 }}>{data.evaluation.dataset.dataset_sha256 ? <>SHA256：<code>{data.evaluation.dataset.dataset_sha256.slice(0, 16)}…</code></> : '生产镜像未打包私有题库（仅宿主离线评测持有）'}</p>
            <ul className="orch-list">
              {integrity.artifacts.map(item => <li key={item.path}><code>{item.path}</code> · {item.match ? '一致' : (!data.evaluation.dataset.dataset_sha256 && item.path === 'examples/evaluation/tasks.json' && !item.present ? '已按生产规范剥离' : '不匹配')}</li>)}
            </ul>
          </article>
          <article className="orch-card">
            <div className="orch-card-head"><div><span className="orch-card-role">ISOLATION</span><h3>评分子进程边界与自检</h3></div><Button size="small" variant="primary" busy={probeBusy} onClick={() => void runIsolationCheck()}>运行子进程隔离自检</Button></div>
            <p>Python：PEP 578 审计钩子 + 环境变量清洗 · TypeScript：Node <code>--permission</code> 工作目录限定（tsc 工具链：{data.evaluation.isolation.node_tsc_available ? '已安装' : '未安装'}）</p>
            {probeResult ? <div style={{ marginTop: 10 }}>
              <p className="detail-hint">最近自检：<code>{probeResult.isolation_probe.preventive_isolation}</code> · 宿主私有数据可达：{String(probeResult.isolation_probe.private_data_reachable)} · 环境变量保留数：{probeResult.isolation_probe.environment_key_count ?? '未知'}</p>
              <ul className="orch-list">
                {probeResult.isolation_probe.checks.map(chk => <li key={chk.name}><code>{chk.name}</code>：{chk.outcome === 'blocked' ? '已阻断 (blocked)' : chk.outcome}</li>)}
              </ul>
            </div> : <p className="detail-hint" style={{ marginTop: 10 }}>点击右上角按钮可运行一次真实隔离探针，核对候选子进程无法读取私有评测集与评分源码。</p>}
          </article>
        </div>
      </section>

      <section className="orch-section">
        <div className="orch-section-head">
          <Compass size={15} /><h2>G5 只读策略参谋与同预算对照</h2>
          {advisor && advisorGovernance && <>
            <Badge tone="neutral">{advisorGovernance.statusLabel}</Badge>
            <Badge tone={advisor.governance.holdout_split_c_excluded ? 'green' : 'red'}>{advisorGovernance.holdoutLabel}</Badge>
          </>}
        </div>
        {advisor && advisor.archive_present ? <>
          <div className="orch-grid">
            <article className="orch-card">
              <div className="orch-card-head"><div><span className="orch-card-role">G5 METRICS</span><h3>Split A/B 实测核心指标</h3></div><Badge tone="neutral">{`${advisor.archive_records_total} 条尝试`}</Badge></div>
              <div className="usage-grid" style={{ marginTop: 10 }}>
                <div><span>等效成功耗时（Token/胜）</span><strong>{formatTokenTotal(advisor.metrics.overall.avg_tokens_per_succeeded_task.effective_tokens_per_success)}</strong></div>
                <div><span>成功样本平均 Token</span><strong>{formatTokenTotal(advisor.metrics.overall.avg_tokens_per_succeeded_task.passed_only_mean_tokens)}</strong></div>
                <div><span>累计实测总耗时</span><strong>{formatDurationSeconds(advisor.metrics.overall.total_duration_seconds)}</strong></div>
                <div><span>重复试验率 / 无效比率</span><strong>{`${formatRatioPercent(advisor.metrics.overall.repeat_trial_rate)} / ${formatRatioPercent(advisor.metrics.overall.invalid_action_ratio)}`}</strong></div>
              </div>
              <p className="detail-hint" style={{ marginTop: 10 }}>宿主工具操作记录：{advisor.metrics.overall.workspace_tool_operations.total} 条（非终态/错误 {advisor.metrics.overall.workspace_tool_operations.invalid_or_uncertain}，占比 {formatRatioPercent(advisor.metrics.overall.workspace_tool_operations.invalid_action_ratio)}）。</p>
            </article>
            <article className="orch-card">
              <div className="orch-card-head"><div><span className="orch-card-role">READ-ONLY ADVICE</span><h3>分题型只读参谋建议</h3></div><Badge tone="neutral">不自动写入调度</Badge></div>
              <ul className="orch-list">
                {advisor.recommendations.map(rec => (
                  <li key={rec.category}>
                    <strong>{rec.category}</strong> → <code>{rec.recommended_arm}</code>（通过率 {formatRatioPercent(rec.observed_pass_rate)} · 单胜 {formatTokenTotal(rec.effective_tokens_per_success)} tokens）
                  </li>
                ))}
              </ul>
              <p className="detail-hint" style={{ marginTop: 8 }}>{advisor.comparison.honest_conclusion}</p>
            </article>
          </div>
          {advisor.comparison.strategies.length > 0 && (
            <article className="orch-card" style={{ marginTop: 12, overflowX: 'auto' }}>
              <div className="orch-card-head">
                <div><span className="orch-card-role">SAME-BUDGET COMPARISON</span><h3>同预算五策略对照（Split B · 预算 {advisor.comparison.budget_calls} 次调用）</h3></div>
                <Badge tone="green">同预算公平重放</Badge>
              </div>
              <table className="orch-table">
                <thead>
                  <tr>
                    <th>策略</th>
                    <th>调用数</th>
                    <th>通过（Wilson 95% CI）</th>
                    <th>总 Token</th>
                    <th>单胜等效 Token</th>
                    <th>相对 Baseline</th>
                    <th>无效占比</th>
                  </tr>
                </thead>
                <tbody>
                  {advisor.comparison.strategies.map(st => (
                    <tr key={st.strategy_id}>
                      <td><strong>{st.label}</strong></td>
                      <td>{st.calls_used}</td>
                      <td>{`${st.passed}/${st.calls_used} (${formatRatioPercent(st.pass_rate)} · ${formatWilsonCi95(st.pass_rate_ci95)})`}</td>
                      <td>{formatTokenTotal(st.total_tokens)}</td>
                      <td>{formatTokenTotal(st.avg_tokens_per_succeeded_task.effective_tokens_per_success)}</td>
                      <td>{st.effective_token_savings_vs_baseline_pct === null ? '—' : `${st.effective_token_savings_vs_baseline_pct > 0 ? '省 ' : '增 '}${Math.abs(st.effective_token_savings_vs_baseline_pct).toFixed(1)}%`}</td>
                      <td>{formatRatioPercent(st.invalid_action_ratio)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {advisor.metrics.pareto_frontier_arm_ids && advisor.metrics.pareto_frontier_arm_ids.length > 0 && (
                <p className="detail-hint" style={{ marginTop: 8 }}>
                  Accuracy × Token 帕累托最优实验臂：{advisor.metrics.pareto_frontier_arm_ids.map(id => <code key={id} style={{ marginRight: 6 }}>{id}</code>)}
                </p>
              )}
              <p className="detail-hint" style={{ marginTop: 8 }}>{advisor.comparison.governance_caveat}</p>
            </article>
          )}
        </> : <p className="orch-note">当前尚未写入 Split A/B 评测归档（<code>eval-advisor/split-ab-attempts.jsonl</code>），只读参谋保持空安全态；不虚构策略建议。</p>}
      </section>

      {data.verifiers && data.verifiers.length > 0 && (
        <section className="orch-section">
          <div className="orch-section-head"><ShieldCheck size={15} /><h2>宿主确定性验证器管线（零模型调用）</h2><span className="orch-meta">{data.verifiers.length} 个已就绪</span></div>
          <div className="orch-grid">
            {data.verifiers.map(item => (
              <article className="orch-card" key={item.id}>
                <div className="orch-card-head"><div><span className="orch-card-role">VERIFIER</span><h3>{item.name}</h3></div><Badge tone="green">确定性就绪</Badge></div>
                <p>ID：<code>{item.id}</code> · 版本：{item.version} · 副作用：{item.side_effect}</p>
              </article>
            ))}
          </div>
        </section>
      )}

      <section className="orch-section">
        <div className="orch-section-head"><Plug size={15} /><h2>已发现的可信扩展插件</h2><span className="orch-meta">{data.plugins.length} 个入口点</span></div>
        {data.plugins.length ? <div className="orch-grid">
          {data.plugins.map((item, idx) => <article className="orch-card" key={`${item.id ?? 'plugin'}-${idx}`}>
            <div className="orch-card-head"><div><span className="orch-card-role">{(item.kind ?? 'plugin').toUpperCase()}</span><h3>{item.name ?? item.id ?? '未知插件'}</h3></div><Badge tone={item.status === 'available' ? 'green' : 'neutral'}>{item.status ?? 'unknown'}</Badge></div>
            <p>ID：<code>{item.id ?? '—'}</code> · 版本：{item.version ?? '—'} · 副作用：{item.side_effect ?? 'unknown'}</p>
          </article>)}
        </div> : <p className="orch-note">当前环境未安装额外 Python 扩展插件（<code>omniharness.plugins</code> 入口点为空）。</p>}
      </section>
    </>}
  </main>
}
