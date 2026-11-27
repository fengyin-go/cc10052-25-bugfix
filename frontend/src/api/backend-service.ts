import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type {
  ActionResult,
  EntryRow,
  OverviewResult,
  PageResult,
  VoucherDetail,
} from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const params = new URLSearchParams(filters)
  // 列表页没有分页器，一次取足够多的记录，避免场景数据落到 20 条之外
  if (!params.has('size')) params.set('size', '200')
  const response = await request(`/api/${key}?${params.toString()}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function updateEntry(
  key: string,
  id: number,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}`, {
    method: 'PATCH',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
  extra?: { values?: Record<string, any>; remark?: string },
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, ...(extra ?? {}) }),
  })
  return await response.json()
}

export async function claimAssociated(key: string): Promise<ActionResult> {
  const response = await request(`/api/${key}/claim-associated`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
  return await response.json()
}

export async function getVoucher(key: string, id: number): Promise<VoucherDetail> {
  const response = await request(`/api/${key}/${id}/voucher`)
  if (!response.ok) throw new Error('受理凭证查回失败')
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}
