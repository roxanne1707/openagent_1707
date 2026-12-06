export type OriginalStatementRow = {
  name: string
  row: number
  values: Record<string, string | null>
}

export type BankEvidenceState = 'observed' | 'candidate' | 'excluded' | 'matched' | 'confirmed'

export type BankEvidenceRow = {
  evidenceId?: string
  reference: string
  amountText: string
  currency?: string
  time?: string
  payouts: string[]
  state: BankEvidenceState
  reason?: string
}

export const bankEvidenceLabels: Record<BankEvidenceState, string> = {
  observed: '已取证',
  candidate: '待核查',
  excluded: '已排除',
  matched: '待人工确认',
  confirmed: '已确认',
}

export const bankEvidenceTones: Record<BankEvidenceState, string> = {
  observed: 'info',
  candidate: 'warning',
  excluded: 'neutral',
  matched: 'warning',
  confirmed: 'success',
}

export const statementFields: Record<string, string> = {
  kind: '记录类型',
  id: '流水编号',
  channel: '渠道',
  currency: '币种',
  amount: '金额',
  time: '业务时间（含时区）',
  order: '订单号',
  transaction: '支付交易号',
  batch: '结算批次号',
  payout: '出款引用',
  state: '交易状态',
  settle_currency: '结算币种',
  fx_rate: '汇率',
  settled_gross: '换汇后原金额',
}

const dateTime = new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'short',
  timeStyle: 'short',
})

export function formatEvidenceTime(value?: string) {
  if (!value) return '—'
  const time = new Date(value)
  return Number.isNaN(time.getTime()) ? value : dateTime.format(time)
}

export function payoutReferences(value?: string): string[] {
  if (!value) return []
  if (value.startsWith('[')) {
    try {
      const references: unknown = JSON.parse(value)
      if (Array.isArray(references)) return references.filter((item): item is string => typeof item === 'string')
    } catch {
      // Preserve an unparsed reference from the original statement.
    }
  }
  return [value]
}
