<template>
  <section class="page" data-module="fund_review">
    <header class="page-head">
      <div>
        <h2>经费核对单</h2>
        <p class="page-desc">
          会计按本轮所选经费导出复核文件交给会签人；文件里的金额、评价和会签资格都来自同一次复核，
          补件不会改写已签发的历史文件。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="reload" type="button" @click="reloadAll">刷新</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" data-testid="review-error">{{ errorMessage }}</p>
    <p v-if="notice" class="notice-text" data-testid="review-notice">{{ notice }}</p>

    <article class="review-card">
      <h3>新建复核文件</h3>
      <div class="filter-bar">
        <label class="filter-item">
          <span>本轮所选经费编号（逗号分隔）</span>
          <input v-model="fundIdsText" data-testid="fund-ids" placeholder="例如 6,7" />
        </label>
        <label class="filter-item">
          <span>文件类型</span>
          <select v-model="sheetKind" data-testid="sheet-kind">
            <option value="trial">试算文件</option>
            <option value="formal">正式经费出账文件</option>
          </select>
        </label>
        <label class="filter-item">
          <span>会签人</span>
          <input v-model="signer" data-testid="signer" placeholder="会签人姓名" />
        </label>
        <button class="btn primary" data-testid="create-sheet" type="button" @click="createSheet">
          导出复核文件
        </button>
      </div>
      <p v-if="pendingFunds.length" class="hint-text">
        待补件经费：{{ pendingFunds.join('、') }}。只有本轮所选经费和严格匹配的本服务评价会进入文件。
      </p>
    </article>

    <h3 class="section-title">复核文件</h3>
    <table class="data-table">
      <thead>
        <tr>
          <th>核对单编号</th><th>类型</th><th>轮次</th><th>会签人</th>
          <th>金额合计</th><th>可付款合计</th><th>暂缺补件</th><th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="sheet in sheets" :key="sheet.sheet_number" :data-testid="`sheet-${sheet.sheet_number}`">
          <td>{{ sheet.sheet_number }}</td>
          <td>{{ sheet.kind === 'formal' ? '正式' : '试算' }}</td>
          <td>{{ sheet.round }}</td>
          <td>{{ sheet.signer || '—' }}</td>
          <td>{{ sheet.金额合计 }}</td>
          <td>{{ sheet.可付款合计 }}</td>
          <td>{{ sheet.暂缺补件数 }}</td>
          <td class="row-actions">
            <button class="link" type="button" :data-testid="`export-${sheet.sheet_number}`" @click="exportSheet(sheet)">
              导出
            </button>
            <button class="link" type="button" :data-testid="`countersign-${sheet.sheet_number}`" @click="countersign(sheet)">
              提交会签
            </button>
            <button class="link" type="button" :data-testid="`supplement-${sheet.sheet_number}`" @click="openSupplement(sheet)">
              评价补件
            </button>
          </td>
        </tr>
        <tr v-if="!sheets.length">
          <td colspan="8" class="empty-state">还没有复核文件，先选择经费导出。</td>
        </tr>
      </tbody>
    </table>

    <h3 class="section-title">会签申请</h3>
    <table class="data-table">
      <thead>
        <tr>
          <th>申请编号</th><th>文件</th><th>类型</th><th>签署人</th>
          <th>可付款</th><th>状态</th><th>付款状态</th><th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in requests" :key="item.id" :data-testid="`request-${item.request_number}`">
          <td>{{ item.request_number }}</td>
          <td>{{ item.sheet_number }}</td>
          <td>{{ item.sheet_kind === 'formal' ? '正式' : '试算' }}</td>
          <td>{{ item.signer }}</td>
          <td>{{ item.可付款金额合计 }}</td>
          <td>{{ item.status }}</td>
          <td>{{ item.付款状态 }}</td>
          <td class="row-actions">
            <button class="link" type="button" :data-testid="`run-${item.request_number}`" @click="runRequest(item)">
              运行待签
            </button>
            <button
              class="link"
              type="button"
              :data-testid="`pay-${item.request_number}`"
              :disabled="item.sheet_kind !== 'formal'"
              @click="payRequest(item)"
            >
              确认付款
            </button>
          </td>
        </tr>
        <tr v-if="!requests.length">
          <td colspan="8" class="empty-state">还没有会签申请。</td>
        </tr>
      </tbody>
    </table>

    <pre v-if="runResult" class="review-result" data-testid="run-result">{{ JSON.stringify(runResult, null, 2) }}</pre>
    <pre v-if="reopenResult" class="review-result" data-testid="reopen-result">{{ JSON.stringify(reopenResult, null, 2) }}</pre>

    <div class="page-actions reopen-bar">
      <label class="filter-item">
        <span>重开核对单编号（逗号分隔）</span>
        <input v-model="reopenText" data-testid="reopen-input" placeholder="例如 RECON-2026-0001,RECON-2026-0002" />
      </label>
      <button class="btn" data-testid="reopen" type="button" @click="reopen">重开复核</button>
    </div>

    <div v-if="supplementSheet" class="modal-backdrop" data-testid="supplement-modal">
      <form class="modal" @submit.prevent="submitSupplement">
        <h3>服务评价补件 · {{ supplementSheet.sheet_number }}</h3>
        <label class="create-field">
          <span>关联服务类型</span>
          <input v-model="supplementValues.关联服务类型" data-testid="supplement-type" required />
        </label>
        <label class="create-field">
          <span>关联服务ID</span>
          <input v-model="supplementValues.关联服务ID" data-testid="supplement-id" required />
        </label>
        <label class="create-field">
          <span>评分</span>
          <input v-model="supplementValues.评分" data-testid="supplement-score" required />
        </label>
        <label class="create-field">
          <span>反馈建议</span>
          <input v-model="supplementValues.反馈建议" data-testid="supplement-feedback" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="supplementSheet = null">取消</button>
          <button class="btn primary" data-testid="submit-supplement" type="submit">提交补件</button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import {
  addSupplement,
  createReviewSheet,
  downloadReviewSheet,
  listReviewRequests,
  listReviewSheets,
  payReviewRequest,
  reopenReviewSheets,
  runReviewRequest,
  submitCountersign,
  type ReviewRequest,
  type ReviewSheet,
} from '@/api/fund-review'

const route = useRoute()
const sheets = ref<ReviewSheet[]>([])
const requests = ref<ReviewRequest[]>([])
const errorMessage = ref('')
const notice = ref('')
const fundIdsText = ref('6,7')
const sheetKind = ref<'trial' | 'formal'>('trial')
const signer = ref('')
const reopenText = ref('')
const runResult = ref<Record<string, unknown> | null>(null)
const reopenResult = ref<Record<string, unknown> | null>(null)
const supplementSheet = ref<ReviewSheet | null>(null)
const supplementValues = ref<Record<string, string>>({})

const pendingFunds = computed(() =>
  sheets.value
    .flatMap((sheet) => sheet.items.filter((item) => item.暂缺补件).map((item) => item.登记编号)),
)

function parseIds(text: string): number[] {
  return text.split(/[,，\s]+/).map((item) => Number(item)).filter((item) => Number.isFinite(item) && item > 0)
}

async function reloadAll() {
  errorMessage.value = ''
  try {
    const [sheetPayload, requestPayload] = await Promise.all([listReviewSheets(), listReviewRequests()])
    sheets.value = sheetPayload.items
    requests.value = requestPayload.items
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '复核数据读取失败'
  }
}

async function createSheet() {
  errorMessage.value = ''
  notice.value = ''
  const ids = parseIds(fundIdsText.value)
  if (!ids.length) {
    errorMessage.value = '请先填写本轮所选经费编号'
    return
  }
  try {
    const result = await createReviewSheet(ids, sheetKind.value, signer.value)
    if (!result.ok) throw new Error(result.message)
    notice.value = result.message
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '生成复核文件失败'
  }
}

async function exportSheet(sheet: ReviewSheet) {
  errorMessage.value = ''
  try {
    await downloadReviewSheet(sheet.sheet_number)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

async function countersign(sheet: ReviewSheet) {
  errorMessage.value = ''
  notice.value = ''
  try {
    const result = await submitCountersign(
      sheet.sheet_number, signer.value || sheet.signer, sheet.kind === 'trial')
    if (!result.ok) throw new Error(result.message)
    notice.value = result.message
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '提交会签失败'
  }
}

function openSupplement(sheet: ReviewSheet) {
  supplementSheet.value = sheet
  const pending = sheet.items.find((item) => item.暂缺补件) ?? sheet.items[0]
  supplementValues.value = {
    关联服务类型: pending?.关联服务类型 ?? '',
    关联服务ID: pending?.关联服务ID ? String(pending.关联服务ID) : '',
    评分: '',
    反馈建议: '',
  }
}

async function submitSupplement() {
  if (!supplementSheet.value) return
  errorMessage.value = ''
  notice.value = ''
  try {
    const result = await addSupplement(supplementSheet.value.sheet_number, supplementValues.value)
    if (!result.ok) throw new Error(result.message)
    notice.value = result.message
    supplementSheet.value = null
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '补件提交失败'
  }
}

async function runRequest(item: ReviewRequest) {
  errorMessage.value = ''
  notice.value = ''
  try {
    runResult.value = await runReviewRequest(item.id)
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '运行待签申请失败'
  }
}

async function payRequest(item: ReviewRequest) {
  errorMessage.value = ''
  notice.value = ''
  const bankRef = window.prompt('请输入银行回执号', `BANK-${Date.now()}`)
  if (!bankRef) return
  try {
    const result = await payReviewRequest(item.id, bankRef, item.sheet_number)
    notice.value = result.message
    if (!result.ok) errorMessage.value = result.message
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '付款失败'
  }
}

async function reopen() {
  errorMessage.value = ''
  notice.value = ''
  const numbers = reopenText.value.split(/[,，\s]+/).filter(Boolean)
  if (numbers.length < 2) {
    errorMessage.value = '请填写两份要重开的核对单编号'
    return
  }
  try {
    reopenResult.value = await reopenReviewSheets(numbers)
    await reloadAll()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '重开复核失败'
  }
}

onMounted(() => {
  const requested = route.query.fund_ids
  if (typeof requested === 'string' && requested.trim()) fundIdsText.value = requested
  void reloadAll()
})
</script>
