<template>
  <section id="sample-handover-panel" class="sample-handover-panel" data-testid="sample-handover-panel">
    <div class="shp-head">
      <div>
        <h3>样本页面 · 交接查看</h3>
        <p class="shp-sub">按样本号查看其对应标本的交接清单与回执；标本未取得有效位置时交接为空，并说明原因（含原单办理条件）。</p>
      </div>
      <div class="shp-pick">
        <select v-model="selectedCode" data-testid="sample-handover-select" @change="onSelectChange">
          <option value="" disabled>选择样本编号…</option>
          <option v-for="s in samples" :key="String(s.id)" :value="String(s['样本编号'])">
            {{ s['样本编号'] }}（{{ s['样本类型'] || '样本' }}）
          </option>
        </select>
        <input v-model="manualCode" data-testid="sample-handover-input" placeholder="或直接输入样本号，如 SAMP-15"
               @keyup.enter="queryManual" />
        <button class="btn primary" type="button" data-testid="sample-handover-query" :disabled="loading" @click="queryManual">
          查看交接
        </button>
        <RouterLink class="btn" to="/handover">到交接台办理</RouterLink>
      </div>
    </div>

    <p v-if="error" class="error-text" role="alert" data-testid="sample-handover-error">{{ error }}</p>
    <p v-else-if="loading" class="shp-muted" role="status">正在读取样本交接…</p>

    <template v-else-if="view">
      <div v-if="view.empty" class="empty-state shp-empty" data-testid="sample-handover-empty">
        <p class="shp-empty-title">样本 {{ view.sample_code }} 的交接记录为空</p>
        <p class="shp-reason" data-testid="sample-handover-reason">{{ view.reason }}</p>
      </div>

      <template v-else>
        <div class="shp-summary">
          <span>对应标本：<strong>{{ view.specimen_codes.join('、') || '—' }}</strong></span>
          <span>待接收事项：<strong>{{ view.pending_items.length }}</strong></span>
          <span>已出回执：<strong>{{ view.receipts.length }}</strong></span>
          <span v-if="view.can_receive" class="text-ok" data-testid="sample-handover-can-receive">可在交接台办理实际接收</span>
        </div>

        <div v-if="view.items.length" class="table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>清单编号</th><th>标本</th><th>位置</th><th>依据单据</th><th>状态</th><th>回执</th></tr>
            </thead>
            <tbody>
              <tr v-for="item in view.items" :key="String(item.id)" :data-testid="`sample-handover-item-${item.id}`">
                <td>{{ item.清单编号 }}</td>
                <td>{{ item.标本编号 }}</td>
                <td>{{ item.位置 }} 位</td>
                <td>{{ item.单据类型 }} {{ item.依据单据 }}</td>
                <td>{{ item.清单状态 }}</td>
                <td>{{ item.回执编号 || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="view.receipts.length" class="table-scroll shp-receipts">
          <table class="data-table">
            <thead>
              <tr><th>回执编号</th><th>标本</th><th>当时实际接收地</th><th>交接员</th><th>接收时间</th></tr>
            </thead>
            <tbody>
              <tr v-for="rc in view.receipts" :key="String(rc.id)" :data-testid="`sample-handover-receipt-${rc.id}`">
                <td>{{ rc.回执编号 }}</td>
                <td>{{ rc.标本编号 }}</td>
                <td><strong class="text-ok">{{ rc.实际接收位置 }} 位</strong></td>
                <td>{{ rc.交接员 }}</td>
                <td>{{ rc.接收时间 }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <p v-if="view.reason" class="shp-reason" data-testid="sample-handover-note">{{ view.reason }}</p>
      </template>
    </template>

    <p v-else class="shp-muted">选择样本编号后，这里展示该样本的交接清单与回执；没有有效位置时会说明原因。</p>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'

import { listEntries } from '@/api/backend-service'
import { handoverApi, type SampleHandoverView } from '@/api/handover'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ focusCode?: string }>()

const samples = ref<EntryRow[]>([])
const selectedCode = ref('')
const manualCode = ref('')
const view = ref<SampleHandoverView | null>(null)
const loading = ref(false)
const error = ref('')

async function loadSamples() {
  try {
    const page = await listEntries('sample')
    samples.value = page.items
  } catch {
    samples.value = []
  }
}

async function loadView(code?: string) {
  const target = (code ?? selectedCode.value ?? manualCode.value).trim()
  if (!target) {
    view.value = null
    return
  }
  loading.value = true
  error.value = ''
  try {
    view.value = await handoverApi.bySample(target)
  } catch (e) {
    view.value = null
    error.value = e instanceof Error ? e.message : '样本交接读取失败'
  } finally {
    loading.value = false
  }
}

function queryManual() {
  selectedCode.value = ''
  void loadView(manualCode.value)
}

function onSelectChange(event: Event) {
  const target = event.target as HTMLSelectElement
  void loadView(target.value)
}

watch(
  () => props.focusCode,
  (code) => {
    if (code) {
      manualCode.value = code
      selectedCode.value = code
      void loadView(code)
    }
  },
)

onMounted(async () => {
  await loadSamples()
  if (props.focusCode) {
    manualCode.value = props.focusCode
    selectedCode.value = props.focusCode
    await loadView(props.focusCode)
  }
})
</script>

<style scoped>
.sample-handover-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
  margin: 16px 0 8px;
}
.shp-head { display: flex; justify-content: space-between; gap: 14px; flex-wrap: wrap; align-items: flex-start; }
.shp-head h3 { margin: 0 0 4px; font-size: 16px; color: #163e32; }
.shp-sub { color: var(--muted); font-size: 12.5px; line-height: 1.7; margin: 0; max-width: 620px; }
.shp-pick { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.shp-pick select, .shp-pick input {
  font: inherit; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px 9px; background: #fff; min-width: 180px;
}
.shp-muted { color: var(--muted); font-size: 13px; }
.shp-empty { padding: 24px 12px; margin-top: 12px; }
.shp-empty-title { font-size: 15px; font-weight: 700; color: #163e32; margin: 0 0 8px; }
.shp-reason { color: #50665e; font-size: 13px; line-height: 1.8; max-width: 900px; margin: 8px 0 0; }
.shp-summary { display: flex; gap: 18px; flex-wrap: wrap; font-size: 13px; margin: 12px 0; color: #344e40; }
.text-ok { color: #175849; font-weight: 600; }
.shp-receipts { margin-top: 12px; }
@media (max-width: 720px) {
  .shp-pick select, .shp-pick input { min-width: 0; width: 100%; }
}
</style>
