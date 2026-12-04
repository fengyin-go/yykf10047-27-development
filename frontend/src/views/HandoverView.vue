<template>
  <section class="page" data-module="handover">
    <header class="page-head">
      <div>
        <h2>样本交接清单 · 交接补录</h2>
        <p class="page-desc">
          标本制作缺少保存位置时，经办人先登记交接补录凭证（可查原标本号与来源样本），
          再凭原交接单 / 更正交接单补填位置；补录结果同步到本清单，交接员按实际接收位置办理回执。
          位置互斥由后端事务保证：两人同时提交只有一个在用位置，同一位置不能重分给另一件标本。
        </p>
      </div>
      <div class="page-actions">
        <RouterLink class="btn" to="/specimen">返回标本制作</RouterLink>
        <RouterLink class="btn primary" to="/sample">查看样本页面交接</RouterLink>
      </div>
    </header>

    <HandoverConsole @changed="onChanged" />

    <footer class="page-foot">
      <span>交接补录台账与样本交接清单实时同步</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { RouterLink } from 'vue-router'

import HandoverConsole from '@/components/HandoverConsole.vue'

const errorMessage = ref('')

function onChanged() {
  // 控制台内部自行刷新；此处保留扩展点（例如刷新概览卡片）。
  errorMessage.value = ''
}
</script>
