import type { EvalIsolationCheckResult, StrategyAdvisorReport, SystemOverview } from './types.ts'

export function formatTokenTotal(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
    return '未知'
  }
  return Math.round(value).toLocaleString('en-US')
}

export function formatRatioPercent(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return '未知'
  }
  return `${(value * 100).toFixed(1)}%`
}

export function formatDurationSeconds(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
    return '未知'
  }
  return `${value.toFixed(1)}s`
}

export function summarizeAdvisorGovernance(report: StrategyAdvisorReport): {
  statusLabel: string
  holdoutLabel: string
} {
  const gov = report.governance
  const statusLabel = gov.read_only && !gov.auto_applied && !gov.mutates_scheduler
    ? '只读建议 · 需人工确认'
    : '策略状态异常'
  const holdoutLabel = gov.holdout_split_c_excluded
    ? `不含 C 集 (已剔除 ${gov.excluded_holdout_c_records})`
    : '未隔离 C 集'
  return { statusLabel, holdoutLabel }
}

export function policyLabel(policy: string, kind: 'failure' | 'revision'): string {
  if (kind === 'failure') {
    return policy === 'deliver_unreviewed' ? '允许降级交付（deliver_unreviewed）' : '严格失败（fail）'
  }
  return policy === 'bounded' ? '启用受限修订（bounded）' : '关闭（off）'
}

export function summarizeEvalReadiness(
  overview: SystemOverview,
  probeResult?: EvalIsolationCheckResult | null,
): { integrityLabel: string; integrityOk: boolean; isolationLabel: string; isolationEnforced: boolean | null } {
  const integrity = probeResult?.integrity ?? overview.evaluation.integrity
  const packagedExcluded =
    !overview.evaluation.dataset.dataset_sha256 &&
    integrity.matched_count === 3 &&
    integrity.frozen_file_count === 4 &&
    integrity.mismatches.length === 1 &&
    integrity.mismatches[0] === 'examples/evaluation/tasks.json'
  const integrityOk = Boolean(integrity.passed || packagedExcluded)
  const integrityLabel = integrity.passed
    ? `完整一致 (${integrity.matched_count}/${integrity.frozen_file_count})`
    : packagedExcluded
      ? '生产容器已剥离题库 (源码 3/3)'
      : `存在偏差 (${integrity.matched_count}/${integrity.frozen_file_count})`

  if (!probeResult) {
    return {
      integrityLabel,
      integrityOk,
      isolationLabel: '待点击自检验证运行时阻断',
      isolationEnforced: null,
    }
  }
  const probe = probeResult.isolation_probe
  const blockedCount = probe.checks.filter(item => item.outcome === 'blocked').length
  if (probe.private_data_reachable === false && probe.preventive_isolation === 'runtime_enforced') {
    return {
      integrityLabel,
      integrityOk,
      isolationLabel: `已阻断 (${blockedCount}/${probe.checks.length})`,
      isolationEnforced: true,
    }
  }
  return {
    integrityLabel,
    integrityOk,
    isolationLabel: probe.private_data_reachable === true ? '未隔离（私有目标仍可读）' : '状态未知',
    isolationEnforced: false,
  }
}
