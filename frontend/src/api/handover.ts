/** 交接补录领域接口：凭证、补录申请、样本交接清单、回执、调位与场景。 */
import { request } from './client'

export type AnyRecord = Record<string, any>

export type HandoverResult = {
  ok: boolean
  message: string
  entry?: AnyRecord | null
  data?: AnyRecord | null
  replayed?: boolean
  missing?: string[]
  created?: string[]
  [key: string]: any
}

export type PageLike<T> = { items: T[]; total: number; [key: string]: any }

export type HandoverOverview = {
  ok: boolean
  stats: Record<string, number>
  positions: AnyRecord[]
  availability: AnyRecord[]
  vouchers: AnyRecord[]
  requests: AnyRecord[]
  list: AnyRecord[]
  receipts: AnyRecord[]
  adjustments: AnyRecord[]
}

export type SampleHandoverView = {
  ok: boolean
  sample_code: string
  sample: AnyRecord | null
  specimen_codes: string[]
  vouchers: AnyRecord[]
  items: AnyRecord[]
  pending_items: AnyRecord[]
  receipts: AnyRecord[]
  requests: AnyRecord[]
  can_receive: boolean
  empty: boolean
  reason: string | null
}

async function readJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  if (!response.ok) {
    throw new Error(`接口返回 ${response.status}，数据未更新`)
  }
  return (await response.json()) as T
}

function postJson<T>(path: string, body: unknown, idempotencyKey?: string): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey
  return readJson<T>(path, {
    method: 'POST',
    headers,
    body: JSON.stringify(body ?? {}),
  })
}

function query(params: Record<string, string | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== '') search.set(key, value)
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const handoverApi = {
  overview(): Promise<HandoverOverview> {
    return readJson<HandoverOverview>('/api/handover/overview')
  },
  loadScenario(): Promise<HandoverResult> {
    return postJson<HandoverResult>('/api/handover/scenario/load', {})
  },
  createVoucher(values: AnyRecord): Promise<HandoverResult> {
    return postJson<HandoverResult>('/api/handover/vouchers', values)
  },
  submitRequest(values: AnyRecord, idempotencyKey?: string): Promise<HandoverResult> {
    return postJson<HandoverResult>('/api/handover/requests', values, idempotencyKey)
  },
  continueRequest(ref: number | string, values: AnyRecord = {}): Promise<HandoverResult> {
    return postJson<HandoverResult>(`/api/handover/requests/${encodeURIComponent(String(ref))}/continue`, values)
  },
  listItems(params: Record<string, string | undefined> = {}): Promise<PageLike<AnyRecord> & { empty_reason?: string }> {
    return readJson(`/api/handover/list${query(params)}`)
  },
  receiveItem(itemRef: number | string, values: AnyRecord): Promise<HandoverResult> {
    return postJson<HandoverResult>(`/api/handover/list/${encodeURIComponent(String(itemRef))}/receive`, values)
  },
  receipts(specimen?: string): Promise<PageLike<AnyRecord>> {
    return readJson(`/api/handover/receipts${query({ specimen })}`)
  },
  relocate(specimenCode: string, values: AnyRecord): Promise<HandoverResult> {
    return postJson<HandoverResult>(
      `/api/handover/specimens/${encodeURIComponent(specimenCode)}/relocate`,
      values,
    )
  },
  bySample(sampleCode: string): Promise<SampleHandoverView> {
    return readJson<SampleHandoverView>(`/api/handover/by-sample/${encodeURIComponent(sampleCode)}`)
  },
  history(specimenCode: string): Promise<AnyRecord> {
    return readJson(`/api/handover/specimens/${encodeURIComponent(specimenCode)}/history`)
  },
}
