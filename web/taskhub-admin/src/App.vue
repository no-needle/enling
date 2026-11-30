<template>
  <el-container class="layout">
    <el-aside width="200px" class="aside">
      <div class="brand">TaskHub</div>
      <el-menu
        :default-active="route.path"
        router
        background-color="#1f2d3d"
        text-color="#ffffff"
        active-text-color="#ffffff"
      >
        <el-menu-item index="/">总览</el-menu-item>
        <el-menu-item index="/apps">应用管理</el-menu-item>
        <el-menu-item index="/devices">设备管理</el-menu-item>
        <el-menu-item index="/shops">店铺管理</el-menu-item>
        <el-menu-item index="/dispatch">任务管理</el-menu-item>
        <el-menu-item index="/product">渠道队列（兼容）</el-menu-item>
        <el-menu-item index="/logs">运行日志</el-menu-item>
      </el-menu>
    </el-aside>
    <el-container>
      <el-header class="header">
        <span class="title">{{ pageTitle }}</span>
        <div class="cfg">
          <el-input
            v-model="baseURL"
            placeholder="API Base（空=同源/代理）"
            style="width: 220px"
            size="small"
            clearable
          />
          <el-input
            v-model="token"
            placeholder="X-Auth-Token"
            style="width: 180px"
            size="small"
            show-password
            clearable
          />
          <el-button size="small" type="primary" @click="save">保存</el-button>
        </div>
      </el-header>
      <el-main>
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { getConfig, saveConfig } from './api'

const route = useRoute()
const cfg = getConfig()
const baseURL = ref(cfg.baseURL)
const token = ref(cfg.token)

const pageTitle = computed(() => {
  if (route.path.startsWith('/apps')) return '应用管理'
  if (route.path.startsWith('/devices')) return '设备管理'
  if (route.path.startsWith('/shops')) return '店铺管理'
  if (route.path.startsWith('/dispatch')) return '任务管理'
  if (route.path.startsWith('/product')) return '渠道队列（兼容）'
  if (route.path.startsWith('/logs')) return '运行日志'
  return '总览'
})

function save() {
  saveConfig({ baseURL: baseURL.value, token: token.value })
  ElMessage.success('已保存到 localStorage')
}
</script>

<style>
html,
body,
#app {
  margin: 0;
  height: 100%;
  font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  background: #f5f7fa;
}
.layout {
  min-height: 100%;
}
.aside {
  background: #1f2d3d;
  color: #fff;
  min-height: 100vh;
}
.brand {
  padding: 20px 16px;
  font-size: 18px;
  font-weight: 600;
  letter-spacing: 0.04em;
}
.aside .el-menu {
  border-right: none;
  background: transparent;
}
.aside .el-menu-item {
  color: #ffffff !important;
}
.aside .el-menu-item:hover,
.aside .el-menu-item.is-active {
  background-color: rgba(255, 255, 255, 0.12) !important;
  color: #ffffff !important;
}
.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: #fff;
  border-bottom: 1px solid #ebeef5;
}
.title {
  font-size: 16px;
  font-weight: 600;
}
.cfg {
  display: flex;
  gap: 8px;
  align-items: center;
}
</style>
