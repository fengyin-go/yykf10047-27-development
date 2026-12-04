<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">实验记录协作台</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">实验室人员协同管理实验方案、试剂配制批次和观测记录，按项目归属核对实验结论。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "实验项目", path: "/project" }, { label: "实验方案", path: "/protocol" }, { label: "试剂配制", path: "/reagent" }, { label: "样本登记", path: "/sample" }, { label: "观测记录", path: "/observation" }, { label: "仪器校准", path: "/instrument" }, { label: "实验结论", path: "/conclusion" }, { label: "偏差记录", path: "/deviation" }, { label: "温控日志", path: "/temperature" }, { label: "耗材领用", path: "/consumable" }, { label: "标本制作", path: "/specimen" }, { label: "样本交接清单", path: "/handover" }, { label: "培养监测", path: "/culture" }, { label: "灭菌记录", path: "/sterilization" }, { label: "溶液标定", path: "/solution" }, { label: "检测方法", path: "/method" }, { label: "方法验证", path: "/validation" }, { label: "废液处理", path: "/waste" }, { label: "安全巡检", path: "/safety" }, { label: "标准物质", path: "/reference" }, { label: "同行评审", path: "/review" }]
</script>
