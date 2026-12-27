<template>
  <main class="config" v-loading="busy">
    <header><div><h2>服务器配置</h2><p>保存后重启调度服务生效。更换数据库不会迁移原有数据，请提前备份。</p></div>
      <el-button type="primary" :disabled="!dirty || busy" @click="save">保存更改</el-button></header>
    <el-alert v-if="notice" :title="notice" :type="failed?'error':'success'" :closable="false"/>
    <el-tabs v-model="active">
      <el-tab-pane v-for="group in groups" :key="group" :name="group" :label="group">
        <div class="fields">
          <label v-for="f in rows.filter(x=>x.group===group)" :key="f.key">{{f.label}}
            <el-select v-if="f.key==='TASKHUB_DB_BACKEND'" v-model="f.value" clearable placeholder="自动选择">
              <el-option label="SQLite" value="sqlite"/><el-option label="MySQL" value="mysql"/>
            </el-select>
            <el-input v-else v-model="f.value" :type="f.secret?'password':'text'" :show-password="f.secret"
              autocomplete="new-password" :placeholder="f.secret && f.configured?'已配置，留空保留原值':'未设置'"/>
          </label>
        </div>
        <p v-if="group==='服务与访问'">Windows 安装版默认仅本机访问。监听 0.0.0.0 可供内网设备连接，请限制防火墙访问范围。网关令牌和签名密钥至少 32 位，轮换后需要重新连接设备或登录。</p>
        <p v-if="group==='数据库'">切换至新的空库前，请先完成管理员初始化。数据库主机、端口和账号应指向调度专用库。</p>
        <p v-if="group==='Redis 通知'">连接地址使用 redis:// 或 rediss:// 格式。未配置时使用进程内通知。</p>
      </el-tab-pane>
    </el-tabs>
  </main>
</template>
<script setup>
// Vue 响应式状态只保存本次编辑值，未修改的字段不提交，防止覆盖其他管理员的更改。
import { computed, onMounted, ref } from 'vue'
import axios from 'axios' // 使用现有登录令牌请求同源管理接口。
import { getJwt } from '../auth'
const rows=ref([]), active=ref(''), notice=ref(''), busy=ref(false), failed=ref(false)
const groups=computed(()=>[...new Set(rows.value.map(f=>f.group))])
const dirty=computed(()=>rows.value.some(f=>f.value!==f.original))
async function request(write=false){
  busy.value=true
  try {
    const headers={Authorization:'Bearer '+getJwt()}
    const url='/api/admin/settings/server'
    if(write){
      const changes=Object.fromEntries(rows.value.filter(f=>f.value!==f.original).map(f=>[f.key,f.value]))
      await axios.put(url,changes,{headers})
      notice.value='已保存，请重启调度服务。'
      for(const f of rows.value)if(f.secret)f.value=''
    }
    const {data}=await axios.get(url,{headers})
    rows.value=data.map(f=>({...f,original:f.value}))
    active.value ||= groups.value[0]
    failed.value=false
  }catch(e){
    failed.value=true
    notice.value=e.response?.data?.detail || '无法访问服务器配置，请检查连接与管理权限。'
  }finally{busy.value=false}
}
const save=()=>request(true)
onMounted(()=>request())
</script>
<style scoped>
.config{max-width:1050px;margin:auto;padding:clamp(18px,3vw,38px);background:var(--el-bg-color);border:1px solid var(--el-border-color-light);border-radius:18px}
header{display:flex;justify-content:space-between;align-items:center;gap:16px;margin-bottom:20px}
h2{margin:0;font-size:21px}p{font-size:13px;line-height:1.8;color:var(--el-text-color-secondary)}
.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr));gap:24px;padding:16px 0}
label{display:grid;gap:9px;font-size:14px}
@media(prefers-reduced-motion:no-preference){.fields{animation:appear .2s ease-out}@keyframes appear{from{opacity:0;transform:translateY(4px)}}}
</style>
