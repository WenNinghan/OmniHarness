import type { RunReceipt, RunVerificationReport } from './types.ts'

export function verifierBadgeTone(status: string | undefined): 'green' | 'red' | 'amber' | 'neutral' {
  const upper = (status ?? '').toUpperCase()
  if (upper === 'PASS') return 'green'
  if (upper === 'FAIL' || upper === 'BLOCKED') return 'red'
  if (upper === 'DISPUTED' || upper === 'UNVERIFIED') return 'amber'
  return 'neutral'
}

export function verifierStatusLabel(status: string | undefined): string {
  const map: Record<string, string> = {
    PASS: '宿主核验通过',
    FAIL: '发现明确冲突/失败',
    UNVERIFIED: '存在未验证项',
    BLOCKED: '受边界阻断',
    DISPUTED: '存在证据冲突',
  }
  return map[(status ?? '').toUpperCase()] ?? (status || '未知')
}

export function receiptDownloadFilename(runId: string): string {
  const safe = runId.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 24) || 'run'
  return `omniharness-${safe}.omnirun.json`
}

export function summarizeReceipt(receipt: RunReceipt): {
  shortHash: string
  hasHmac: boolean
  unknownCount: number
  uncertainCount: number
  eventCount: number
  verificationLabel: string
} {
  return {
    shortHash: receipt.integrity.payload_sha256.slice(0, 16),
    hasHmac: Boolean(receipt.integrity.host_attestation_hmac),
    unknownCount: receipt.payload.epistemic_honesty.unknown_items.length,
    uncertainCount: receipt.payload.epistemic_honesty.uncertain_operation_ids.length,
    eventCount: receipt.payload.event_chain.count,
    verificationLabel: verifierStatusLabel(receipt.payload.host_verification.overall_status),
  }
}

export function formatWilsonCi95(ci?: { low: number; high: number } | null): string {
  if (!ci) return '—'
  return `${(ci.low * 100).toFixed(1)}%–${(ci.high * 100).toFixed(1)}%`
}

export function totalVerifierFindings(report: RunVerificationReport | null): number {
  if (!report) return 0
  return report.results.reduce((sum, item) => sum + item.findings.length, 0)
}
