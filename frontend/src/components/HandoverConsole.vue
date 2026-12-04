<template>
  <section class="handover-console" :class="{ embedded: embedded }" data-testid="handover-console">
    <div class="hc-toolbar">
      <div>
        <h3 class="hc-title">交接补录办理台</h3>
        <p class="hc-sub">先登记缺保存位置的标本（留存原标本号与来源样本），再凭原单 / 更正交接单补填位置；
          补录结果同步样本交接清单，交接员按实际接收位置办理回执。</p>
      </div>
      <div class="hc-toolbar-actions">
        <button class="btn" data-testid="handover-load-scenario" type="button" :disabled="busy" @click="loadScenario">
          载入 S14/S15 场景
        </button>
        <button class="btn" data-testid="handover-refresh" type="button" :disabled="busy" @click="refresh">刷新台账</button>
      </div>
    </div>

    <p v-if="message" class="hc-message" :class="message.kind" role="status" data-testid="handover-message">
      {{ message.text }}
    </p>

    <div class="stat-row hc-stats">
      <article class="stat-card"><span class="stat-label">待补凭证</span><strong class="stat-value">{{ stats.pending_location ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">待接收清单</span><strong class="stat-value">{{ stats.list_pending ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">在用位置</span><strong class="stat-value">{{ stats.active_positions ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">交接回执</span><strong class="stat-value">{{ stats.receipts ?? 0 }}</strong></article>
      <article class="stat-card"><span class="stat-label">冲突失败项</span><strong class="stat-value">{{ stats.conflicts ?? 0 }}</strong></article>
    </div>

    <div class="hc-grid">
      <div class="hc-card">
        <h4>① 登记交接补录凭证（待补位置）</h4>
        <form class="hc-form" @submit.prevent="submitVoucher">
          <label><span>原标本号 *</span>
            <input v-model="voucherForm.code" data-testid="handover-voucher-code" placeholder="如 S14" />
          </label>
          <label><span>来源样本（样本号）*</span>
            <input v-model="voucherForm.sample" data-testid="handover-voucher-sample" placeholder="如 SAMP-14" />
          </label>
          <label><span>经办人</span>
            <input v-model="voucherForm.actor" data-testid="handover-voucher-actor" placeholder="如 原经办人" />
          </label>
          <label><span>位置限制（仅可接收位置，如 S15 填 A）</span>
            <input v-model="voucherForm.limit" data-testid="handover-voucher-limit" placeholder="可留空" />
          </label>
          <label class="hc-full"><span>缺位置说明 / 备注</span>
            <input v-model="voucherForm.note" data-testid="handover-voucher-note" placeholder="保存位置缺失原因" />
          </label>
          <div class="hc-form-actions">
            <button class="btn primary" data-testid="handover-voucher-submit" type="submit" :disabled="busy">登记凭证</button>
          </div>
        </form>
      </div>

      <div class="hc-card">
        <h4>② 提交补录申请（指定位置与依据单据）</h4>
        <form class="hc-form" @submit.prevent="submitRequestForm">
          <label><span>标本编号 *</span>
            <input v-model="requestForm.code" list="hc-voucher-codes" data-testid="handover-request-code" placeholder="如 S14" />
            <datalist id="hc-voucher-codes">
              <option v-for="v in overview?.vouchers ?? []" :key="String(v.id)" :value="String(v.原标本号)" />
            </datalist>
          </label>
          <label><span>申请位置 *</span>
            <input v-model="requestForm.location" data-testid="handover-request-location" placeholder="A 位 / B / D" />
          </label>
          <label><span>经办人</span>
            <input v-model="requestForm.actor" data-testid="handover-request-actor" placeholder="原经办人 / 接班人" />
          </label>
          <label><span>依据单据编号</span>
            <input v-model="requestForm.sheetNo" data-testid="handover-request-sheet" placeholder="如 HJ-14-CORR" />
          </label>
          <label><span>单据类型</span>
            <select v-model="requestForm.sheetType" data-testid="handover-request-type">
              <option value="原交接单">原交接单</option>
              <option value="更正交接单">更正交接单</option>
            </select>
          </label>
          <label><span>幂等键（丢包重试用）</span>
            <span class="hc-key-row">
              <input v-model="requestForm.idemKey" data-testid="handover-request-idem" placeholder="留空则按内容指纹去重" />
              <button class="btn ghost" type="button" data-testid="handover-gen-key" @click="requestForm.idemKey = genKey()">生成</button>
            </span>
          </label>
          <label class="hc-check"><input type="checkbox" v-model="requestForm.correction" data-testid="handover-request-correction" />
            <span>本申请依据更正交接单（可取代同标本旧位置）</span></label>
          <div class="hc-form-actions">
            <button class="btn primary" data-testid="handover-request-submit" type="submit" :disabled="busy">提交补录申请</button>
            <button class="btn" type="button" data-testid="handover-burst" :disabled="busy" @click="runBurst">
              并发提交 S14-A / S14-B / S15-A
            </button>
          </div>
        </form>
      </div>
    </div>

    <div class="hc-card" data-testid="handover-availability">
      <h4>位置占用与当班办理条件（据原单说明）</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>位置</th><th>状态</th><th>在用标本</th><th>申请编号</th><th>依据单据</th><th>交接状态 / 实际接收地</th></tr>
          </thead>
          <tbody>
            <tr v-for="p in overview?.positions ?? []" :key="p.位置" :data-testid="`handover-position-${p.位置}`"
                :data-status="p.状态">
              <td><strong>{{ p.位置 }} 位</strong></td>
              <td><span class="badge" :class="p.状态 === '在用' ? 'badge-busy' : 'badge-free'">{{ p.状态 }}</span></td>
              <td>{{ p.标本编号 ?? '—' }}</td>
              <td>{{ p.申请编号 ?? '—' }}</td>
              <td>{{ p.依据单据 ?? '—' }}</td>
              <td>{{ p.交接状态 ?? '—' }}{{ p.实际接收位置 ? `（实际 ${p.实际接收位置} 位）` : '' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <ul class="hc-availability-list">
        <li v-for="a in overview?.availability ?? []" :key="a.标本编号"
            :data-testid="`handover-availability-${a.标本编号}`" :data-can-process="String(a.can_process)">
          <strong>{{ a.标本编号 }}</strong>
          <span v-if="a.位置限制">（仅限 {{ a.位置限制 }} 位）</span>：
          <span :class="a.can_process ? 'text-ok' : 'text-bad'">
            {{ a.can_process ? '当班可办理交接' : '当班暂不能办理' }}
          </span>
          <span v-if="a.reason" class="hc-reason">— {{ a.reason }}</span>
        </li>
      </ul>
    </div>

    <div class="hc-card">
      <div class="hc-card-head">
        <h4>③ 样本交接清单（补录结果同步，交接员据此实际接收）</h4>
        <span class="hc-filter">
          <input v-model="listFilter" data-testid="handover-list-filter" placeholder="按标本号筛选，如 S15"
                 @keyup.enter="applyListFilter" />
          <button class="btn" type="button" data-testid="handover-list-query" @click="applyListFilter">查询</button>
          <button class="btn ghost" type="button" @click="resetListFilter">全部</button>
          <button class="btn linklike" type="button" data-testid="handover-quick-s15" @click="quickFilter('S15')">只看 S15</button>
          <button class="btn linklike" type="button" @click="quickFilter('S14')">只看 S14</button>
        </span>
      </div>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>清单编号</th><th>标本编号</th><th>来源样本</th><th>接收位置</th>
              <th>依据单据</th><th>经办人</th><th>清单状态</th><th>回执</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in listItems" :key="String(item.id)" :data-testid="`handover-list-row-${item.id}`"
                :data-status="item.清单状态">
              <td>{{ item.清单编号 }}</td>
              <td>{{ item.标本编号 }}</td>
              <td>{{ item.来源样本 }}</td>
              <td><strong>{{ item.位置 }} 位</strong></td>
              <td>{{ item.单据类型 }} {{ item.依据单据 }}</td>
              <td>{{ item.经办人 ?? '—' }}</td>
              <td><span class="badge" :class="item.清单状态 === '待接收' ? 'badge-wait' : 'badge-done'">{{ item.清单状态 }}</span></td>
              <td>{{ item.回执编号 || '—' }}</td>
              <td class="row-actions">
                <button v-if="item.清单状态 === '待接收'" class="link" type="button"
                        :data-testid="`handover-receive-${item.id}`" @click="openReceive(item)">实际接收</button>
                <span v-else class="hc-muted">已接收</span>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-if="!listItems.length" class="empty-state hc-empty" data-testid="handover-list-empty">
          <p>当前筛选条件下没有可办理的交接清单事项。</p>
          <p v-if="listReason" class="hc-empty-reason" data-testid="handover-list-empty-reason">{{ listReason }}</p>
          <p v-else class="hc-empty-reason">标本尚未取得有效位置（待补）时，交接清单为空；请先登记补录凭证并提交位置申请。</p>
        </div>
      </div>
    </div>

    <div class="hc-card">
      <h4>④ 补录申请台账（冲突失败项可从原单继续；重试读取第一次结果）</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>申请编号</th><th>标本</th><th>申请位置</th><th>单据</th><th>经办人</th><th>状态</th><th>处理说明</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="req in overview?.requests ?? []" :key="String(req.id)" :data-testid="`handover-request-row-${req.id}`"
                :data-status="req.申请状态">
              <td>{{ req.申请编号 }}</td>
              <td>{{ req.标本编号 }}</td>
              <td>{{ req.申请位置 }} 位<span v-if="req.是否更正" class="hc-corr">更正</span></td>
              <td>{{ req.单据类型 }} {{ req.单据编号 }}</td>
              <td>{{ req.经办人 ?? '—' }}</td>
              <td><span class="badge" :class="requestBadgeClass(req.申请状态)">{{ req.申请状态 }}</span></td>
              <td class="hc-msg-cell">{{ req.结果说明 }}</td>
              <td class="row-actions">
                <button v-if="req.申请状态 === '冲突' || req.申请状态 === '已拒绝'" class="link" type="button"
                        :data-testid="`handover-continue-${req.id}`" :disabled="busy" @click="continueReq(req)">
                  从原单继续
                </button>
                <span v-else class="hc-muted">—</span>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!(overview?.requests ?? []).length" class="hc-muted hc-pad">暂无补录申请。</p>
      </div>
    </div>

    <div class="hc-card">
      <h4>⑤ 交接回执历史（固定记录当时实际接收地；交接后调位不改写）</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>回执编号</th><th>标本</th><th>来源样本</th><th>申请位置</th><th>实际接收位置</th><th>交接员</th><th>接收时间</th><th>依据单据</th><th>调位</th></tr>
          </thead>
          <tbody>
            <tr v-for="rc in overview?.receipts ?? []" :key="String(rc.id)" :data-testid="`handover-receipt-row-${rc.id}`">
              <td>{{ rc.回执编号 }}</td>
              <td>{{ rc.标本编号 }}</td>
              <td>{{ rc.来源样本 }}</td>
              <td>{{ rc.申请位置 ?? '—' }} 位</td>
              <td><strong class="text-ok">{{ rc.实际接收位置 }} 位</strong></td>
              <td>{{ rc.交接员 }}</td>
              <td>{{ rc.接收时间 }}</td>
              <td>{{ rc.单据类型 }} {{ rc.依据单据 }}</td>
              <td class="row-actions">
                <button class="link" type="button" :data-testid="`handover-relocate-${rc.标本编号}`"
                        :disabled="busy" @click="openRelocate(rc)">交接后调位</button>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!(overview?.receipts ?? []).length" class="hc-muted hc-pad">暂无交接回执；完成实际接收后在此留痕。</p>
      </div>
      <div v-if="(overview?.adjustments ?? []).length" class="hc-adjustments" data-testid="handover-adjustments">
        <p class="hc-sub">调位记录：</p>
        <ul>
          <li v-for="adj in overview?.adjustments ?? []" :key="String(adj.id)"
              :data-testid="`handover-adjustment-${adj.id}`">
            {{ adj.调整编号 }}：标本 {{ adj.标本编号 }} {{ adj.原位置 ?? '待补' }} → {{ adj.新位置 }} 位
            （{{ adj.操作人 }}，{{ adj.调整时间 }}；原因：{{ adj.调整原因 }}）
          </li>
        </ul>
      </div>
    </div>

    <!-- 实际接收弹窗 -->
    <div v-if="receiveTarget" class="modal-backdrop" data-testid="handover-receive-modal">
      <form class="modal hc-modal" @submit.prevent="confirmReceive">
        <h3>办理实际交接接收</h3>
        <p class="hc-sub">清单 {{ receiveTarget.清单编号 }}：标本 {{ receiveTarget.标本编号 }}，
          申请位置 {{ receiveTarget.位置 }} 位。请核对现场实际接收位置。</p>
        <label class="create-field"><span>交接员</span>
          <input v-model="receiveForm.officer" data-testid="handover-receive-officer" />
        </label>
        <label class="create-field"><span>实际接收位置</span>
          <input v-model="receiveForm.location" data-testid="handover-receive-location" />
        </label>
        <label class="create-field"><span>备注</span>
          <input v-model="receiveForm.note" data-testid="handover-receive-note" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" data-testid="handover-receive-cancel" @click="receiveTarget = null">取消</button>
          <button class="btn primary" type="submit" data-testid="handover-receive-confirm" :disabled="busy">确认接收并出回执</button>
        </div>
      </form>
    </div>

    <!-- 调位弹窗 -->
    <div v-if="relocateTarget" class="modal-backdrop" data-testid="handover-relocate-modal">
      <form class="modal hc-modal" @submit.prevent="confirmRelocate">
        <h3>交接后调整保存位置</h3>
        <p class="hc-sub">标本 {{ relocateTarget.标本编号 }} 原回执 {{ relocateTarget.回执编号 }}
          仍固定记录实际接收地 {{ relocateTarget.实际接收位置 }} 位；调位只更新当前占用与调位记录。</p>
        <label class="create-field"><span>新位置 *</span>
          <input v-model="relocateForm.location" data-testid="handover-relocate-location" placeholder="如 C" />
        </label>
        <label class="create-field"><span>操作人</span>
          <input v-model="relocateForm.operator" data-testid="handover-relocate-operator" />
        </label>
        <label class="create-field"><span>调整原因</span>
          <input v-model="relocateForm.reason" data-testid="handover-relocate-reason" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" data-testid="handover-relocate-cancel" @click="relocateTarget = null">取消</button>
          <button class="btn primary" type="submit" data-testid="handover-relocate-confirm" :disabled="busy">确认调位</button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { handoverApi, type HandoverOverview, type HandoverResult } from '@/api/handover'

const emit = defineEmits<{ (e: 'changed'): void }>()

withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false })

const busy = ref(false)
const overview = ref<HandoverOverview | null>(null)
const listItems = ref<AnyRecord[]>([])
const listReason = ref<string | null>(null)
const listFilter = ref('')
const message = ref<{ kind: 'ok' | 'error' | 'info'; text: string } | null>(null)

const voucherForm = reactive({ code: 'S14', sample: 'SAMP-14', actor: '原经办人', limit: '', note: '' })
const requestForm = reactive({
  code: 'S14',
  location: 'A',
  actor: '原经办人',
  sheetNo: 'HJ-2026-014-ORIG',
  sheetType: '原交接单',
  idemKey: '',
  correction: false,
  note: '',
})

const receiveTarget = ref<AnyRecord | null>(null)
const receiveForm = reactive({ officer: '交接员', location: '', note: '' })
const relocateTarget = ref<AnyRecord | null>(null)
const relocateForm = reactive({ location: '', operator: '库管员', reason: '柜位调整' })

const stats = computed<Record<string, number>>(() => overview.value?.stats ?? {})

type AnyRecord = Record<string, any>

function genKey(): string {
  return `hv-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

function showMessage(kind: 'ok' | 'error' | 'info', text: string) {
  message.value = { kind, text }
}

async function refresh() {
  const [ov, list] = await Promise.all([
    handoverApi.overview(),
    handoverApi.listItems({ specimen: listFilter.value.trim() || undefined }),
  ])
  overview.value = ov
  listItems.value = list.items
  listReason.value = list.empty_reason ?? null
}

async function loadScenario() {
  busy.value = true
  try {
    const r = await handoverApi.loadScenario()
    showMessage(r.ok ? 'ok' : 'error', r.message)
    await refresh()
    emit('changed')
  } catch (error) {
    showMessage('error', error instanceof Error ? error.message : '场景加载失败')
  } finally {
    busy.value = false
  }
}

async function applyListFilter() {
  await refresh()
}

function resetListFilter() {
  listFilter.value = ''
  void refresh()
}

function quickFilter(code: string) {
  listFilter.value = code
  void refresh()
}

async function submitVoucher() {
  busy.value = true
  try {
    const r: HandoverResult = await handoverApi.createVoucher({
      标本编号: voucherForm.code.trim(),
      来源样本: voucherForm.sample.trim(),
      经办人: voucherForm.actor.trim(),
      位置限制: voucherForm.limit.trim(),
      备注: voucherForm.note.trim(),
    })
    showMessage(r.ok ? 'ok' : 'error', r.message)
    if (r.ok) {
      voucherForm.code = ''
      voucherForm.sample = ''
      voucherForm.note = ''
    }
    await refresh()
    emit('changed')
  } catch (error) {
    showMessage('error', error instanceof Error ? error.message : '凭证登记失败')
  } finally {
    busy.value = false
  }
}

function buildRequestPayload() {
  const correction = requestForm.correction || requestForm.sheetType.includes('更正')
  return {
    标本编号: requestForm.code.trim(),
    申请位置: requestForm.location.trim(),
    经办人: requestForm.actor.trim(),
    单据编号: requestForm.sheetNo.trim(),
    单据类型: requestForm.sheetType,
    是否更正: correction,
    备注: requestForm.note.trim(),
    幂等键: requestForm.idemKey.trim() || genKey(),
  }
}

async function submitRequestForm() {
  busy.value = true
  try {
    const payload = buildRequestPayload()
    const r = await handoverApi.submitRequest(payload, payload.幂等键)
    showMessage(r.ok ? 'ok' : 'error', r.message)
    requestForm.idemKey = ''
    await refresh()
    emit('changed')
  } catch (error) {
    showMessage('error', error instanceof Error ? error.message : '补录申请提交失败')
  } finally {
    busy.value = false
  }
}

async function runBurst() {
  busy.value = true
  const stamp = Date.now()
  const burst = [
    { 标本编号: 'S14', 申请位置: 'A位', 经办人: '原经办人', 单据编号: `HJ-14-ORIG-${stamp}`, 单据类型: '原交接单', 幂等键: `burst-${stamp}-s14a` },
    { 标本编号: 'S14', 申请位置: 'B', 经办人: '接班人', 单据编号: `HJ-14-CORR-${stamp}`, 单据类型: '更正交接单', 是否更正: true, 幂等键: `burst-${stamp}-s14b` },
    { 标本编号: 'S15', 申请位置: 'A', 经办人: 'S15当班', 单据编号: `HJ-15-ORIG-${stamp}`, 单据类型: '原交接单', 幂等键: `burst-${stamp}-s15a` },
  ]
  try {
    const results = await Promise.all(burst.map((payload) => handoverApi.submitRequest(payload, payload.幂等键)))
    const summary = results
      .map((r, i) => `${['S14-A', 'S14-B', 'S15-A'][i]}：${r.ok ? '已处理' : '未分配'}（${(r.entry as AnyRecord | null)?.申请状态 ?? '—'}）`)
      .join('；')
    showMessage('info', `三份申请已并发提交：${summary}。系统保证同一位置不重分、同一标本只有一个在用位置；失败项可在台账中从原单继续。`)
    await refresh()
    emit('changed')
  } catch (error) {
    showMessage('error', error instanceof Error ? error.message : '并发提交失败')
  } finally {
    busy.value = false
  }
}

async function continueReq(req: AnyRecord) {
  busy.value = true
  try {
    const r = await handoverApi.continueRequest(req.id, { 经办人: req.经办人 ?? '' })
    showMessage(r.ok ? 'ok' : 'error', r.message)
    await refresh()
    emit('changed')
  } catch (error) {
    showMessage('error', error instanceof Error ? error.message : '继续办理失败')
  } finally {
    busy.value = false
  }
}

function openReceive(item: AnyRecord) {
  receiveTarget.value = item
  receiveForm.officer = '交接员'
  receiveForm.location = String(item.位置 ?? '')
  receiveForm.note = ''
}

async function confirmReceive() {
  if (!receiveTarget.value) return
  busy.value = true
  try {
    const r = await handoverApi.receiveItem(receiveTarget.value.id, {
      交接员: receiveForm.officer.trim() || '交接员',
      实际位置: receiveForm.location.trim(),
      备注: receiveForm.note.trim(),
    })
    showMessage(r.ok ? 'ok' : 'error', r.message)
    if (r.ok) receiveTarget.value = null
    await refresh()
    emit('changed')
  } catch (error) {
    showMessage('error', error instanceof Error ? error.message : '接收失败')
  } finally {
    busy.value = false
  }
}

function openRelocate(receipt: AnyRecord) {
  relocateTarget.value = receipt
  relocateForm.location = ''
  relocateForm.operator = '库管员'
  relocateForm.reason = '柜位调整'
}

async function confirmRelocate() {
  if (!relocateTarget.value) return
  busy.value = true
  try {
    const code = String(relocateTarget.value.标本编号)
    const r = await handoverApi.relocate(code, {
      新位置: relocateForm.location.trim(),
      操作人: relocateForm.operator.trim(),
      原因: relocateForm.reason.trim(),
    })
    showMessage(r.ok ? 'ok' : 'error', r.message)
    if (r.ok) relocateTarget.value = null
    await refresh()
    emit('changed')
  } catch (error) {
    showMessage('error', error instanceof Error ? error.message : '调位失败')
  } finally {
    busy.value = false
  }
}

function requestBadgeClass(status: string): string {
  if (status === '已占用' || status === '已交接') return 'badge-done'
  if (status === '冲突' || status === '已拒绝') return 'badge-bad'
  if (status === '已更正取代') return 'badge-wait'
  return 'badge-free'
}

onMounted(async () => {
  try {
    await handoverApi.loadScenario()
    await refresh()
    emit('changed')
  } catch (error) {
    showMessage('error', error instanceof Error ? error.message : '交接台数据读取失败')
  }
})
</script>

<style scoped>
.handover-console { display: flex; flex-direction: column; gap: 14px; }
.hc-toolbar { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.hc-title { font-size: 18px; margin: 0 0 4px; color: #163e32; }
.hc-sub { color: var(--muted); font-size: 12.5px; line-height: 1.7; margin: 0; max-width: 760px; }
.hc-toolbar-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.hc-message { border-radius: 8px; padding: 10px 14px; font-size: 13px; line-height: 1.6; margin: 0; border: 1px solid var(--border); background: #fff; }
.hc-message.ok { border-color: #9fc7b4; background: #eef7f1; color: #175849; }
.hc-message.error { border-color: #e4a7a0; background: #fdf1ef; color: #b42318; }
.hc-message.info { border-color: #c9d8ef; background: #eef4fd; color: #1f4e9e; }
.hc-stats { margin: 0; }
.hc-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 14px; }
.hc-card { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
.hc-card h4 { margin: 0 0 12px; font-size: 15px; color: #163e32; }
.hc-card-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
.hc-card-head h4 { margin: 0; }
.hc-filter { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
.hc-filter input { min-width: 150px; font: inherit; border: 1px solid #9eafa4; border-radius: 6px; padding: 7px 9px; }
.hc-form { display: flex; flex-direction: column; gap: 10px; }
.hc-form label { display: flex; flex-direction: column; gap: 4px; font-size: 12.5px; color: var(--muted); }
.hc-form input, .hc-form select { font: inherit; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px 9px; background: #fff; color: #1f2937; }
.hc-full { grid-column: 1 / -1; }
.hc-key-row { display: flex; gap: 6px; }
.hc-key-row input { flex: 1; }
.hc-check { flex-direction: row !important; align-items: center; gap: 8px; color: #344e40 !important; }
.hc-check input { min-height: auto; }
.hc-form-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 2px; }
.badge { display: inline-block; border-radius: 999px; padding: 2px 10px; font-size: 12px; white-space: nowrap; }
.badge-busy { background: #fdecc8; color: #8a5a00; }
.badge-free { background: #e6ede7; color: #344e40; }
.badge-wait { background: #e3edf7; color: #1f4e9e; }
.badge-done { background: #dcefe4; color: #175849; }
.badge-bad { background: #fbe3e0; color: #b42318; }
.text-ok { color: #175849; }
.text-bad { color: #b42318; }
.hc-reason { color: var(--muted); }
.hc-availability-list { margin: 12px 0 0; padding-left: 0; list-style: none; display: flex; flex-direction: column; gap: 6px; font-size: 13px; line-height: 1.6; }
.hc-empty { padding: 22px 12px; }
.hc-empty-reason { max-width: 900px; margin: 6px auto 0; line-height: 1.7; }
.hc-msg-cell { min-width: 220px; color: #50665e; font-size: 12.5px; line-height: 1.6; }
.hc-corr { display: inline-block; margin-left: 6px; background: #e3edf7; color: #1f4e9e; border-radius: 4px; padding: 0 6px; font-size: 11px; }
.hc-muted { color: var(--muted); font-size: 12.5px; }
.hc-pad { padding: 8px 4px; }
.linklike { border: none; background: none; color: var(--brand); cursor: pointer; padding: 0 4px; min-height: auto; font: inherit; }
.hc-adjustments { margin-top: 10px; border-top: 1px dashed var(--border); padding-top: 10px; }
.hc-adjustments ul { margin: 6px 0 0; padding-left: 18px; font-size: 12.5px; line-height: 1.9; color: #344e40; }
.hc-modal { width: min(520px, 100%); }
@media (max-width: 720px) {
  .hc-grid { grid-template-columns: 1fr; }
  .hc-filter input { min-width: 0; width: 100%; }
}
</style>
