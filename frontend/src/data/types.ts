/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ActionPrompt = {
  label: string
  required: boolean
  placeholder?: string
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
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  /** 不推进状态顺序、由领域服务单独处理的动作（如养护方案的登记收卷）。 */
  extraActions?: string[]
  /** 由系统/领域逻辑维护、登记表单中不允许手填的字段。 */
  readonlyFields?: string[]
  /** 动作执行前需要补充的信息，remark 字段提交给后端。 */
  actionPrompts?: Record<string, ActionPrompt>
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
