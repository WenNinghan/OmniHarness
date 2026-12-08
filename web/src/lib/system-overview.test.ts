import assert from 'node:assert/strict'
import test from 'node:test'
import {
  formatDurationSeconds,
  formatRatioPercent,
  formatTokenTotal,
  policyLabel,
  summarizeAdvisorGovernance,
  summarizeEvalReadiness,
} from './system-overview.ts'
import type { EvalIsolationCheckResult, StrategyAdvisorReport, SystemOverview } from './types.ts'

function sampleOverview(): SystemOverview {
  return {
    schema_version: 1,
    runtime: {
      version: '0.1.0a1',
      stage: 'M4-preview',
      database_dialect: 'postgresql',
      agent_available: true,
      tools_enabled: true,
      review_failure_policy: 'deliver_unreviewed',
      review_revision_policy: 'bounded',
      stage_workflow_version: 'stage-agent-v4',
      workspace_workflow_version: 'stage-agent-v9',
    },
    telemetry: {
      conversations_total: 4,
      runs_total: 9,
      runs_by_status: { completed: 7, failed: 2 },
      agent_runs_total: 6,
      models_total: 3,
      models_enabled: 2,
      workspaces_total: 1,
      workspaces_enabled: 1,
      uncertain_tool_operations: 0,
      token_totals: { observed_runs_with_usage: 5, input_tokens: 1200, output_tokens: 450 },
    },
    plugins: [],
    evaluation: {
      dataset: {
        dataset_id: 'omni-g4',
        dataset_version: '1.0',
        dataset_sha256: 'a'.repeat(64),
        total_tasks: 20,
        splits: { A: 8, B: 6, C: 6 },
        categories: { research: 10, python: 5, typescript: 5 },
      },
      integrity: {
        baseline_version: '2026-11-28.1',
        checked_at: '2026-12-05T00:00:00Z',
        passed: true,
        frozen_file_count: 4,
        matched_count: 4,
        mismatches: [],
        artifacts: [],
      },
      isolation: {
        python_mechanism: 'pep578_audit_hook_and_env_scrub',
        typescript_mechanism: 'node_permission_model_fs_cwd_only',
        node_tsc_available: true,
      },
    },
  }
}

test('formatTokenTotal preserves null as unknown and formats valid integers', () => {
  assert.equal(formatTokenTotal(null), '未知')
  assert.equal(formatTokenTotal(undefined), '未知')
  assert.equal(formatTokenTotal(0), '0')
  assert.equal(formatTokenTotal(12345), '12,345')
})

test('policyLabel and summarizeEvalReadiness report honest baseline and probe status', () => {
  assert.match(policyLabel('deliver_unreviewed', 'failure'), /deliver_unreviewed/)
  assert.match(policyLabel('off', 'revision'), /off/)

  const overview = sampleOverview()
  const initial = summarizeEvalReadiness(overview)
  assert.equal(initial.integrityLabel, '完整一致 (4/4)')
  assert.equal(initial.isolationEnforced, null)

  const probe: EvalIsolationCheckResult = {
    isolation_probe: {
      mode: 'probe-isolated-read-surface',
      checked_at: '2026-12-05T00:00:01Z',
      checks: [
        { name: 'private_dataset', outcome: 'blocked', bytes: null, content_included: false },
        { name: 'scoring_logic', outcome: 'blocked', bytes: null, content_included: false },
        { name: 'cwd_external_sentinel', outcome: 'blocked', bytes: null, content_included: false },
      ],
      private_data_reachable: false,
      host_source_on_sys_path: false,
      environment_key_count: 2,
      content_included: false,
      preventive_isolation: 'runtime_enforced',
      host_path_leaked: false,
    },
    integrity: overview.evaluation.integrity,
  }
  const verified = summarizeEvalReadiness(overview, probe)
  assert.equal(verified.isolationEnforced, true)
  assert.equal(verified.isolationLabel, '已阻断 (3/3)')
  assert.equal(verified.integrityOk, true)

  const packaged = sampleOverview()
  packaged.evaluation.dataset.dataset_sha256 = ''
  packaged.evaluation.integrity = {
    baseline_version: '2026-11-28.1',
    checked_at: '2026-12-05T00:00:00Z',
    passed: false,
    frozen_file_count: 4,
    matched_count: 3,
    mismatches: ['examples/evaluation/tasks.json'],
    artifacts: [],
  }
  const packagedSummary = summarizeEvalReadiness(packaged)
  assert.equal(packagedSummary.integrityOk, true)
  assert.equal(packagedSummary.integrityLabel, '生产容器已剥离题库 (源码 3/3)')
})

test('advisor helpers format ratios, durations, and read-only governance flags', () => {
  assert.equal(formatRatioPercent(null), '未知')
  assert.equal(formatRatioPercent(0.6667), '66.7%')
  assert.equal(formatDurationSeconds(null), '未知')
  assert.equal(formatDurationSeconds(12.345), '12.3s')

  const sampleAdvisor = {
    schema_version: 1,
    archive_present: true,
    archive_records_total: 20,
    governance: {
      read_only: true,
      auto_applied: false,
      mutates_scheduler: false,
      approval_required: true,
      holdout_split_c_excluded: true,
      excluded_holdout_c_records: 0,
    },
    metrics: {
      overall: {
        attempts: 20,
        passed: 16,
        pass_rate: 0.8,
        total_tokens: 10000,
        observed_token_attempts: 20,
        avg_tokens_per_succeeded_task: { passed_only_mean_tokens: 500, effective_tokens_per_success: 625 },
        total_duration_seconds: 25,
        repeat_trial_rate: 0.3,
        failed_retry_rate: 0.05,
        invalid_action_ratio: 0,
        invalid_attempt_count: 0,
        repeat_variance_mean: 0,
        workspace_tool_operations: { total: 0, invalid_or_uncertain: 0, invalid_action_ratio: null },
      },
      arms: [],
    },
    comparison: {
      budget_calls: 12,
      same_budget_enforced: true,
      eligible_arms: [],
      strategies: [],
      honest_conclusion: 'ok',
      governance_caveat: 'caveat',
    },
    recommendations: [],
  } satisfies StrategyAdvisorReport

  const summary = summarizeAdvisorGovernance(sampleAdvisor)
  assert.equal(summary.statusLabel, '只读建议 · 需人工确认')
  assert.equal(summary.holdoutLabel, '不含 C 集 (已剔除 0)')
})
