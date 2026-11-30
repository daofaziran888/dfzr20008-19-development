/** 经费核对单：导出复核、评价补件、会签与付款的请求封装。 */
import { request } from './client'

export type ReviewItem = {
  经费ID: number
  登记编号: string
  支出项目: string
  金额: number
  已签金额: number
  可付款金额: number
  会签资格: string
  暂缺补件: boolean
  关联服务类型: string
  关联服务ID: number | null
  评价: Record<string, unknown> | null
  佐证: Record<string, unknown>[]
}

export type ReviewSheet = {
  sheet_number: string
  kind: 'trial' | 'formal'
  round: number
  signer: string
  status: string
  created_at: string
  items: ReviewItem[]
  金额合计: number
  可付款合计: number
  暂缺补件数: number
}

export type ReviewRequest = {
  id: number
  request_number: string
  sheet_number: string
  sheet_kind: string
  signer: string
  status: string
  付款状态: string
  可付款金额合计: number
  已签金额合计: number
}

export type RunResult = {
  ok: boolean
  request_number: string
  可付款金额合计: number
  本申请可执行付款合计: number
  items: {
    经费ID: number
    金额: number
    已签金额: number
    可付款金额: number
    会签资格: string
    原文件保留的佐证: Record<string, unknown>[]
    补件佐证: Record<string, unknown> | null
    承接文件: string | null
    继续办理: string
  }[]
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) throw new Error('复核接口请求失败')
  return (await response.json()) as T
}

export async function createReviewSheet(
  fundIds: number[],
  kind: 'trial' | 'formal',
  signer: string,
): Promise<{ ok: boolean; message: string; sheet?: ReviewSheet }> {
  return postJson('/api/business/fund-review/sheets', {
    fund_ids: fundIds,
    kind,
    signer,
  })
}

export async function listReviewSheets(): Promise<{ items: ReviewSheet[] }> {
  const response = await request('/api/business/fund-review/sheets')
  if (!response.ok) throw new Error('核对单列表读取失败')
  return await response.json()
}

export async function downloadReviewSheet(
  sheetNumber: string,
  fallbackNumber = sheetNumber,
): Promise<void> {
  const response = await request(
    `/api/business/fund-review/sheets/${encodeURIComponent(sheetNumber)}/export`,
  )
  if (!response.ok) throw new Error('核对单导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${fallbackNumber}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function addSupplement(
  sheetNumber: string,
  values: Record<string, string>,
): Promise<{ ok: boolean; message: string }> {
  return postJson(`/api/business/fund-review/sheets/${encodeURIComponent(sheetNumber)}/supplements`, {
    values,
  })
}

export async function supplementEvaluation(
  evalId: number,
  sheetNumber: string,
): Promise<{ ok: boolean; message: string }> {
  return postJson(`/api/service_eval/${evalId}/supplement`, {
    sheet_number: sheetNumber,
  })
}

export async function submitCountersign(
  sheetNumber: string,
  signer: string,
  withholdPayment: boolean,
): Promise<{ ok: boolean; message: string; request?: ReviewRequest }> {
  return postJson(`/api/business/fund-review/sheets/${encodeURIComponent(sheetNumber)}/countersign`, {
    signer,
    withhold_payment: withholdPayment,
  })
}

export async function listReviewRequests(): Promise<{ items: ReviewRequest[] }> {
  const response = await request('/api/business/fund-review/requests')
  if (!response.ok) throw new Error('会签申请读取失败')
  return await response.json()
}

export async function runReviewRequest(requestId: number): Promise<RunResult> {
  return postJson(`/api/business/fund-review/requests/${requestId}/run`, {})
}

export async function payReviewRequest(
  requestId: number,
  bankRef: string,
  sheetNumber?: string,
): Promise<{ ok: boolean; message: string; duplicate?: boolean }> {
  return postJson(`/api/business/fund-review/requests/${requestId}/pay`, {
    bank_ref: bankRef,
    sheet_number: sheetNumber,
  })
}

export async function reopenReviewSheets(sheetNumbers: string[]): Promise<Record<string, unknown>> {
  return postJson('/api/business/fund-review/reopen', { sheet_numbers: sheetNumbers })
}
