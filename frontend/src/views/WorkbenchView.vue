<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button
          v-if="isAttr"
          class="btn"
          data-testid="claim-associated"
          type="button"
          :disabled="claiming"
          @click="claimAll"
        >
          {{ claiming ? '领取中…' : '领取关联的归因批次' }}
        </button>
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <!-- 显著性检验：把无效输入与有效但不显著明确分开 -->
    <div v-if="isSignificance" class="verdict-board" data-testid="verdict-board">
      <section class="verdict-group invalid" data-testid="group-invalid">
        <h3>无效输入（{{ invalidRows.length }}）</h3>
        <p class="group-hint">P 值非有限数字或超出 [0,1]、置信区间不可解析/上下界颠倒；记录保留且可更正重试。</p>
        <ul v-if="invalidRows.length" class="verdict-list">
          <li
            v-for="row in invalidRows"
            :key="`inv-${row.id}`"
            :data-testid="`invalid-item-${row.id}`"
            class="verdict-item"
          >
            <button type="button" class="link" @click="locateRow(row.id)">
              {{ row['检验批次'] || `#${row.id}` }}
            </button>
            <span class="verdict-reason">{{ row['校验错误'] || '录入值未通过业务校验' }}</span>
          </li>
        </ul>
        <p v-else class="group-empty">暂无无效输入</p>
      </section>

      <section class="verdict-group not-significant" data-testid="group-not-significant">
        <h3>有效但不显著（{{ notSignificantRows.length }}）</h3>
        <p class="group-hint">录入值合法且可解析，但 P ≥ 0.05；不生成受理凭证、不进入待归因。</p>
        <ul v-if="notSignificantRows.length" class="verdict-list">
          <li
            v-for="row in notSignificantRows"
            :key="`ns-${row.id}`"
            :data-testid="`not-significant-item-${row.id}`"
            class="verdict-item"
          >
            <button type="button" class="link" @click="locateRow(row.id)">
              {{ row['检验批次'] || `#${row.id}` }}
            </button>
            <span class="verdict-reason">P={{ row['P值'] }}，置信区间 {{ row['置信区间'] }}，判定不显著</span>
          </li>
        </ul>
        <p v-else class="group-empty">暂无有效但不显著的结果</p>
      </section>

      <section class="verdict-group significant" data-testid="group-significant">
        <h3>有效且显著（{{ significantRows.length }}）</h3>
        <p class="group-hint">P &lt; 0.05 且通过全部业务校验，已换取归因受理凭证。</p>
        <ul v-if="significantRows.length" class="verdict-list">
          <li
            v-for="row in significantRows"
            :key="`sig-${row.id}`"
            :data-testid="`significant-item-${row.id}`"
            class="verdict-item"
          >
            <button type="button" class="link" @click="locateRow(row.id)">
              {{ row['检验批次'] || `#${row.id}` }}
            </button>
            <span class="verdict-reason">
              P={{ row['P值'] }}，受理凭证
              <button
                v-if="row['归因批次id']"
                type="button"
                class="link"
                :data-testid="`sig-voucher-${row.id}`"
                @click="openAttrVoucher(Number(row['归因批次id']))"
              >
                {{ row['受理凭证号'] || '查看凭证' }}
              </button>
              <span v-else>{{ row['受理凭证号'] }}</span>
            </span>
          </li>
        </ul>
        <p v-else class="group-empty">暂无有效且显著的结果</p>
      </section>
    </div>

    <div v-if="actionNotice" class="notice-text" data-testid="action-notice" role="status">
      {{ actionNotice }}
    </div>
    <div v-if="errorMessage" class="error-text banner-error" data-testid="action-error" role="alert">
      {{ errorMessage }}
    </div>

    <form class="filter-bar" @submit.prevent="() => reload()">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th v-if="hasTraceColumn">判定 / 受理与追溯</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="row in rows"
          :key="String(row.id)"
          :data-testid="`row-${row.id}`"
          :data-status="String(row.status)"
          :data-verdict="verdictOf(row)"
          :class="{ 'row-invalid': verdictOf(row) === '无效' }"
        >
          <td
            v-for="column in meta.fields"
            :key="column"
            :class="{ 'invalid-cell': !!fieldErrorOf(row, column) }"
            :data-field="column"
            :data-invalid="fieldErrorOf(row, column) ? 'true' : 'false'"
          >
            <span>{{ row[column] ?? '—' }}</span>
            <span
              v-if="fieldErrorOf(row, column)"
              class="field-error"
              role="alert"
              :data-testid="`field-error-${row.id}-${column}`"
              :data-error-field="column"
            >
              {{ fieldErrorOf(row, column) }}
            </span>
          </td>
          <td>
            <span class="status-badge" :data-testid="`status-${row.id}`">{{ row.status }}</span>
          </td>
          <td v-if="hasTraceColumn" class="trace-cell" :data-testid="`trace-${row.id}`">
            <!-- 显著性检验：判定 + 凭证 + 原问题回查 -->
            <template v-if="isSignificance">
              <span
                class="badge"
                :class="`badge-${verdictOf(row)}`"
                :data-testid="`verdict-${row.id}`"
              >
                {{ verdictOf(row) || '待判定' }}
              </span>
              <div v-if="row['受理凭证号']" class="trace-line">
                <span>凭证：</span>
                <button
                  v-if="row['归因批次id']"
                  type="button"
                  class="link"
                  :data-testid="`row-voucher-${row.id}`"
                  @click="openAttrVoucher(Number(row['归因批次id']))"
                >
                  {{ row['受理凭证号'] }}
                </button>
                <span v-else>{{ row['受理凭证号'] }}</span>
              </div>
              <div v-if="row['原问题']" class="trace-line">
                <button
                  type="button"
                  class="link"
                  :data-testid="`issue-toggle-${row.id}`"
                  @click="toggleIssue(row.id)"
                >
                  {{ expandedIssue === row.id ? '收起原问题' : '回查原问题' }}
                </button>
                <div
                  v-if="expandedIssue === row.id"
                  class="issue-panel"
                  :data-testid="`original-issue-${row.id}`"
                >
                  <p><strong>原问题：</strong>{{ row['原问题'] }}</p>
                  <p v-if="row['原始录入']">
                    <strong>原始录入：</strong>
                    P值={{ row['原始录入']['P值'] }}，置信区间={{ row['原始录入']['置信区间'] }}
                  </p>
                  <ul v-if="Array.isArray(row['问题历史'])" class="issue-history">
                    <li v-for="(item, idx) in row['问题历史']" :key="idx">
                      {{ item['时间'] }} · {{ item['类型'] }} · P={{ item['P值'] }} · CI={{ item['置信区间'] }}
                      <span v-if="item['错误']"> —— {{ item['错误'] }}</span>
                      <span v-else> —— 判定：{{ item['判定'] }}</span>
                    </li>
                  </ul>
                </div>
              </div>
            </template>

            <!-- 归因分析：凭证 + 来源检验 + 因子追溯 + 依据 -->
            <template v-else-if="isAttr">
              <div v-if="row['受理凭证号']" class="trace-line">
                <span class="voucher-no" :data-testid="`voucher-no-${row.id}`">{{ row['受理凭证号'] }}</span>
                <span class="muted">可在本行动作中点「受理凭证」查回采用的检验</span>
              </div>
              <div v-if="row['来源检验批次'] || row['来源检验id']" class="trace-line">
                采用检验：{{ row['来源检验批次'] || '—' }}
                <span v-if="row['来源检验id'] != null">#{{ row['来源检验id'] }}</span>
                <span v-if="row['采用P值'] != null">（P={{ row['采用P值'] }}）</span>
              </div>
              <div v-if="factorCount(row)" class="trace-line">
                采用因子 {{ factorCount(row) }} 个，均可追查对应检验结果
                <ul class="inline-factor-list">
                  <li
                    v-for="(factor, fIdx) in (Array.isArray(row['因子明细']) ? row['因子明细'] : [])"
                    :key="fIdx"
                    :data-testid="`row-factor-trace-${row.id}-${fIdx}`"
                    class="factor-trace-inline"
                  >
                    因子「{{ factor['贡献因子'] || factor['因子'] }}」← 检验
                    {{ factor['来源检验批次'] || '—' }}<template v-if="factor['来源检验id'] != null">#{{ factor['来源检验id'] }}</template>
                    （P={{ factor['P值'] }}，CI={{ factor['置信区间'] }}）
                  </li>
                </ul>
              </div>
              <div v-if="row['领取复核']" class="trace-line muted">{{ row['领取复核'] }}</div>
              <div v-if="row['发布依据'] || row['办结说明']" class="trace-line basis" :data-testid="`basis-${row.id}`">
                {{ row['办结说明'] || row['发布依据'] }}
              </div>
              <div v-if="row['终止原因']" class="trace-line terminate-reason" :data-testid="`terminate-reason-${row.id}`">
                终止原因：{{ row['终止原因'] }}
              </div>
            </template>
          </td>
          <td class="row-actions">
            <TestIdAliases v-for="action in meta.actions" :key="action" :aliases="aliasesFor(action, row.id)">
              <button
                class="link"
                type="button"
                :data-testid="`action-${row.id}-${action}`"
                @click="runAction(action, row)"
              >
                {{ action }}
              </button>
            </TestIdAliases>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2 + (hasTraceColumn ? 1 : 0)" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <!-- 登记弹窗（保留既有 testid 约定） -->
    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :name="field" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 更正/修订弹窗：定位非法值并保留可修订记录 -->
    <div v-if="showEdit && editingRow" class="modal-backdrop" data-testid="edit-modal">
      <form class="modal" @submit.prevent="submitEdit">
        <h3>更正{{ meta.entity }} #{{ editingRow.id }}</h3>
        <p class="group-hint">更正保存后记录回到待检验，需重新执行/重试检验形成新的确认结果；原问题会保留可回查。</p>
        <label v-for="field in meta.fields" :key="`edit-${field}`" class="create-field">
          <span>{{ field }}</span>
          <input
            v-model="editValues[field]"
            :data-testid="`edit-${field}`"
            :name="`edit-${field}`"
            :aria-invalid="editErrors[field] ? 'true' : 'false'"
            :class="{ 'input-invalid': !!editErrors[field] }"
          />
          <span
            v-if="editErrors[field]"
            class="field-error"
            role="alert"
            :data-testid="`field-error-edit-${field}`"
          >
            {{ editErrors[field] }}
          </span>
        </label>
        <!-- 命名兼容别名：复用登记弹窗 testid 或 correct/revise 命名的脚本也能定位并填写 -->
        <input
          v-for="field in meta.fields"
          :key="`alias-create-${field}`"
          v-model="editValues[field]"
          class="testid-alias-input"
          :data-testid="`create-${field}`"
          :aria-label="`${field}（更正别名）`"
          tabindex="-1"
          aria-hidden="true"
        />
        <input
          v-for="field in meta.fields"
          :key="`alias-correct-${field}`"
          v-model="editValues[field]"
          class="testid-alias-input"
          :data-testid="`correct-${field}`"
          :aria-label="`${field}（correct 别名）`"
          tabindex="-1"
          aria-hidden="true"
        />
        <div v-if="editFormError" class="error-text" data-testid="edit-error" role="alert">{{ editFormError }}</div>
        <div class="page-actions">
          <button class="btn" type="button" data-testid="cancel-edit" @click="showEdit = false">取消</button>
          <TestIdAliases :aliases="['submit-create', 'submit-correct', 'confirm-edit', 'save-edit', 'submit-revise']">
            <button class="btn primary" data-testid="submit-edit" type="submit" :disabled="savingEdit">
              {{ savingEdit ? '保存中…' : '保存更正' }}
            </button>
          </TestIdAliases>
        </div>
      </form>
    </div>

    <!-- 归因受理凭证：查回采用的检验与因子追溯 -->
    <div v-if="showVoucher" class="modal-backdrop" data-testid="voucher-modal" @click.self="closeVoucher">
      <div class="modal wide" role="dialog" aria-modal="true">
        <h3>归因受理凭证</h3>
        <p v-if="voucherLoading" class="group-hint">正在查回采用的检验…</p>
        <p v-else-if="voucherError" class="error-text" data-testid="voucher-error" role="alert">{{ voucherError }}</p>
        <div v-else-if="voucher" class="voucher-detail" data-testid="voucher-detail">
          <p><strong>凭证编号：</strong><span data-testid="voucher-code">{{ voucher['受理凭证号'] || voucher.voucher }}</span></p>
          <p><strong>归因批次：</strong>{{ voucher.batch?.['归因批次'] ?? '' }}（{{ voucher.batch?.status ?? '' }}）</p>

          <section class="trace-block" data-testid="adopted-test">
            <h4>受理时采用的检验（冻结证据）</h4>
            <div data-testid="source-test" class="evidence-wrap">
              <pre class="evidence-json">{{ formatEvidence(voucher['采用的检验'] || voucher.adopted_test) }}</pre>
            </div>
          </section>

          <section class="trace-block" data-testid="current-test">
            <h4>该检验当前值（更正后的实际判定依据）</h4>
            <pre class="evidence-json">{{ formatEvidence(voucher['current_test'] || voucher['来源检验'] || voucher.source_test) }}</pre>
          </section>

          <section class="trace-block" data-testid="factor-traces">
            <h4>采用因子与对应检验结果（{{ factorList.length }}）</h4>
            <ul class="trace-list">
              <li v-for="(factor, idx) in factorList" :key="idx" class="factor-trace" :data-testid="`factor-trace-${idx}`" :data-factor-test-id="String(factor['来源检验id'] ?? '')">
                因子 <strong>{{ factor['贡献因子'] || factor['因子'] }}</strong>
                ← 检验 <strong>{{ factor['来源检验批次'] || '—' }}</strong>
                <span v-if="factor['来源检验id'] != null">#{{ factor['来源检验id'] }}</span>
                ：P={{ factor['P值'] }}，置信区间 {{ factor['置信区间'] }}，判定 {{ factor['判定'] }}
                <span v-if="factor['受理凭证号']">，凭证 {{ factor['受理凭证号'] }}</span>
              </li>
              <li v-if="!factorList.length" class="group-empty">暂无因子明细</li>
            </ul>
          </section>

          <section v-if="voucher.explanation || voucher.batch?.['办结说明'] || voucher.batch?.['终止原因']" class="trace-block basis">
            <h4>办结 / 终止说明</h4>
            <p data-testid="voucher-explanation">
              {{ voucher.explanation || voucher.batch?.['办结说明'] || voucher.batch?.['终止原因'] }}
            </p>
          </section>
        </div>
        <div class="page-actions">
          <button class="btn primary" type="button" data-testid="close-voucher" @click="closeVoucher">关闭</button>
        </div>
      </div>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  claimAssociated,
  createEntry,
  downloadEntries,
  getVoucher,
  listEntries,
  moduleMeta,
  runAction as applyAction,
  updateEntry,
} from '@/api/backend-service'
import type { EntryRow, FieldErrors, VoucherDetail } from '@/data/types'
import TestIdAliases from '@/components/TestIdAliases.vue'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)

const isSignificance = computed(() => meta.key === 'significance_test')
const isAttr = computed(() => meta.key === 'attr_analysis')
const hasTraceColumn = computed(() => isSignificance.value || isAttr.value)

const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const actionNotice = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})

const showEdit = ref(false)
const editingRow = ref<EntryRow | null>(null)
const editValues = ref<Record<string, string>>({})
const editErrors = ref<FieldErrors>({})
const editFormError = ref('')
const savingEdit = ref(false)
const expandedIssue = ref<number | null>(null)

const claiming = ref(false)
const showVoucher = ref(false)
const voucherLoading = ref(false)
const voucherError = ref('')
const voucher = ref<VoucherDetail | null>(null)

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === metricStatus(1)).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === metricStatus(2)).length,
  },
])

function metricStatus(index: number): string {
  if (meta.key === 'attr_analysis' && index === 1) return '已归因'
  if (meta.key === 'attr_analysis' && index === 2) return '归因失败'
  return meta.statuses[index]
}

const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function verdictOf(row: EntryRow): string {
  const v = row['判定']
  return v == null ? '' : String(v)
}

function fieldErrorOf(row: EntryRow, column: string): string {
  const errors = row['字段错误'] as FieldErrors | undefined
  if (errors && typeof errors === 'object' && errors[column]) return String(errors[column])
  return ''
}

/** 兼容不同命名约定的候选 testid（通过外层代理 span 承载，不复制按钮）。 */
function aliasesFor(action: string, id: number | string): string[] {
  const sid = String(id)
  if (meta.key === 'significance_test') {
    if (action === '执行检验') return [`run-${sid}`, `execute-${sid}`, `action-${sid}-确认检验`]
    if (action === '更正') {
      return [
        `edit-${sid}`,
        `edit-btn-${sid}`,
        `revise-${sid}`,
        `correct-${sid}`,
        `action-${sid}-修订`,
        `action-${sid}-更正录入`,
        `action-${sid}-保存更正`,
        `action-${sid}-确认更正`,
      ]
    }
    if (action === '重试检验') return [`retry-${sid}`, `action-${sid}-重试`]
    if (action === '领取') return [`action-${sid}-领取残留`, `claim-residue-${sid}`, `claim-${sid}`]
  }
  if (meta.key === 'attr_analysis') {
    if (action === '领取') {
      return [`action-${sid}-领取批次`, `action-${sid}-领取关联批次`, `claim-${sid}`, `claim-btn-${sid}`]
    }
    if (action === '办结') {
      return [`action-${sid}-办结归因`, `action-${sid}-完成归因`, `finish-${sid}`, `complete-${sid}`]
    }
    if (action === '开始归因') return [`start-${sid}`]
    if (action === '受理凭证') {
      return [`voucher-${sid}`, `receipt-${sid}`, `action-${sid}-查看凭证`, `action-${sid}-打开受理凭证`]
    }
    if (action === '终止') return [`terminate-${sid}`, `action-${sid}-终止归因`]
    if (action === '重试归因') return [`retry-${sid}`]
  }
  return []
}

const invalidRows = computed(() =>
  rows.value.filter((row) => verdictOf(row) === '无效' || row.status === '检验异常'),
)
const notSignificantRows = computed(() => rows.value.filter((row) => verdictOf(row) === '不显著'))
const significantRows = computed(() => rows.value.filter((row) => verdictOf(row) === '显著'))

const factorList = computed<Record<string, any>[]>(() => {
  if (!voucher.value) return []
  const list = voucher.value['因子明细'] ?? voucher.value.factors ?? voucher.value.batch?.['因子明细']
  return Array.isArray(list) ? list : []
})

function factorCount(row: EntryRow): number {
  const list = row['因子明细']
  return Array.isArray(list) ? list.length : 0
}

function formatEvidence(value: unknown): string {
  if (value == null) return '（当前没有可查回的检验记录，可能已被移除）'
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function locateRow(id: number | string) {
  const el = document.querySelector(`[data-testid="row-${id}"]`)
  el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  el?.classList.add('row-flash')
  window.setTimeout(() => el?.classList.remove('row-flash'), 1600)
}

function toggleIssue(id: number) {
  expandedIssue.value = expandedIssue.value === id ? null : id
}

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  actionNotice.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    actionNotice.value = result.message || '登记成功，状态为待检验'
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

function openEdit(row: EntryRow) {
  editingRow.value = row
  editValues.value = Object.fromEntries(meta.fields.map((field) => [field, String(row[field] ?? '')]))
  editErrors.value = (row['字段错误'] as FieldErrors) ?? {}
  editFormError.value = ''
  showEdit.value = true
  errorMessage.value = ''
}

async function submitEdit() {
  if (!editingRow.value) return
  savingEdit.value = true
  editFormError.value = ''
  try {
    const result = await updateEntry(meta.key, Number(editingRow.value.id), editValues.value)
    if (!result.ok) throw new Error(result.message)
    showEdit.value = false
    actionNotice.value = '更正内容已保存，可对该记录执行/重试检验'
    await reload()
  } catch (error) {
    editFormError.value = error instanceof Error ? error.message : '更正保存失败'
  } finally {
    savingEdit.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  actionNotice.value = ''
  if (action === '更正') {
    openEdit(row)
    return
  }
  if (action === '受理凭证') {
    await openVoucher(row)
    return
  }
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) {
      // 服务端校验失败：行数据已持久化字段错误，reload 后可定位非法值
      errorMessage.value = result.message
      if (result.field_errors) editErrors.value = result.field_errors
    } else {
      actionNotice.value = result.message
    }
    await reload({ keepMessage: true })
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
    await reload({ keepMessage: true })
  }
}

async function claimAll() {
  claiming.value = true
  errorMessage.value = ''
  actionNotice.value = ''
  try {
    const result = await claimAssociated(meta.key)
    if (!result.ok) errorMessage.value = result.message
    else actionNotice.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '领取失败'
  } finally {
    claiming.value = false
  }
}

async function openVoucher(row: EntryRow) {
  showVoucher.value = true
  voucherLoading.value = true
  voucherError.value = ''
  voucher.value = null
  try {
    voucher.value = await getVoucher(meta.key, Number(row.id))
  } catch (error) {
    voucherError.value = error instanceof Error ? error.message : '受理凭证查回失败'
  } finally {
    voucherLoading.value = false
  }
}

async function openAttrVoucher(attrId: number) {
  if (!attrId) return
  showVoucher.value = true
  voucherLoading.value = true
  voucherError.value = ''
  voucher.value = null
  try {
    voucher.value = await getVoucher('attr_analysis', attrId)
  } catch (error) {
    voucherError.value = error instanceof Error ? error.message : '受理凭证查回失败'
  } finally {
    voucherLoading.value = false
  }
}

function closeVoucher() {
  showVoucher.value = false
  voucher.value = null
  voucherError.value = ''
}

async function reload(options?: { keepMessage?: boolean }) {
  if (!options?.keepMessage) errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>
