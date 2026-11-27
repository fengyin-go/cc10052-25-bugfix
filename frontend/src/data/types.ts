/** 纯前端数据层的公共类型：与全栈版后端返回的结构保持一致，换回后端时页面不用改。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: any
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type FieldErrors = Record<string, string>

export type ActionResult = {
  ok: boolean
  message: string
  entry?: EntryRow | null
  field_errors?: FieldErrors | null
  data?: Record<string, any> | null
}

export type VoucherDetail = {
  voucher?: string
  受理凭证号?: string
  batch?: EntryRow
  adopted_test?: EntryRow | Record<string, any>
  采用的检验?: EntryRow | Record<string, any>
  current_test?: EntryRow | null
  来源检验?: EntryRow | null
  source_test?: EntryRow | null
  factors?: Record<string, any>[]
  因子明细?: Record<string, any>[]
  explanation?: string
  [key: string]: any
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
