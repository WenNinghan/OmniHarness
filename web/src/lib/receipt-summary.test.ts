import assert from 'node:assert/strict'
import test from 'node:test'
import {
  formatWilsonCi95,
  receiptDownloadFilename,
  summarizeReceipt,
  totalVerifierFindings,
  verifierBadgeTone,
  verifierStatusLabel,
} from './receipt-summary.ts'
import type { RunReceipt, RunVerificationReport } from './types.ts'

test('verifierBadgeTone and labels map canonical statuses safely', () => {
  assert.equal(verifierBadgeTone('PASS'), 'green')
  assert.equal(verifierBadgeTone('FAIL'), 'red')
  assert.equal(verifierBadgeTone('UNVERIFIED'), 'amber')
  assert.equal(verifierBadgeTone('unknown'), 'neutral')
  assert.equal(verifierStatusLabel('PASS'), '宿主核验通过')
  assert.equal(verifierStatusLabel('FAIL'), '发现明确冲突/失败')
})

test('receiptDownloadFilename strips unsafe characters', () => {
  assert.equal(receiptDownloadFilename('run_123/../../bad'), 'omniharness-run_123bad.omnirun.json')
  assert.equal(receiptDownloadFilename(''), 'omniharness-run.omnirun.json')
})

test('summarizeReceipt extracts hash, HMAC presence, unknowns, and verifier summary', () => {
  const report: RunVerificationReport = {
    schema_version: 1,
    run_id: 'run-abc',
    run_status: 'completed',
    overall_status: 'UNVERIFIED',
    host_attested: true,
    zero_llm_calls: true,
    verifiers_executed: 2,
    actionable_failure_count: 0,
    actionable_failures: [],
    results: [
      {
        verifier_id: 'builtin-code-gate-verifier',
        verifier_name: 'Code Gate Verifier',
        status: 'UNVERIFIED',
        host_attested: true,
        metrics: {},
        findings: [
          {
            code: 'MISSING_COMMAND_VERIFICATION',
            severity: 'MEDIUM',
            status: 'UNVERIFIED',
            location: 'run',
            message: '未运行命令验证',
          },
        ],
      },
    ],
  }
  const receipt: RunReceipt = {
    receipt_schema: 'omniharness.receipt.v1',
    payload: {
      receipt_schema: 'omniharness.receipt.v1',
      generated_at: '2026-12-08T00:00:00Z',
      run: { id: 'run-abc', status: 'completed' },
      event_chain: { count: 7, first_sequence: 1, last_sequence: 7, chain_sha256: 'c'.repeat(64) },
      usage: { input_tokens: 120, output_tokens: 60, total_tokens: 180, cost_usd: null },
      tool_operations: [],
      artifact_count: 2,
      host_verification: report,
      epistemic_honesty: {
        host_attested_facts_only: true,
        uncertain_operation_ids: [],
        unknown_items: ['usage:cost_usd_unknown'],
        cost_known: false,
      },
    },
    integrity: {
      canonical_encoding: 'utf-8-sorted-json-v1',
      payload_sha256: 'abcdef1234567890' + '0'.repeat(48),
      binding_id: 'bind0001',
      host_attestation_hmac: 'f'.repeat(64),
    },
  }
  const summary = summarizeReceipt(receipt)
  assert.equal(summary.shortHash, 'abcdef1234567890')
  assert.equal(summary.hasHmac, true)
  assert.equal(summary.unknownCount, 1)
  assert.equal(summary.uncertainCount, 0)
  assert.equal(summary.eventCount, 7)
  assert.equal(summary.verificationLabel, '存在未验证项')
  assert.equal(totalVerifierFindings(report), 1)
})

test('formatWilsonCi95 renders percentage interval or dash', () => {
  assert.equal(formatWilsonCi95({ low: 0.4234, high: 0.8812 }), '42.3%–88.1%')
  assert.equal(formatWilsonCi95(null), '—')
})
