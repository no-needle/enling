<template>
  <main class="sms" v-loading="busy">
    <header>
      <div><h2>短信服务</h2><p>管理企业验证渠道，按请求编号核对结果。无法确认归属时，请人工验证。</p></div>
      <el-button @click="refresh" :disabled="dirty || busy">刷新记录</el-button>
    </header>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <template v-if="loaded">
      <section>
        <article>
          <div class="title"><h3>接入配置</h3><el-switch v-model="form.enabled" active-text="启用" /></div>
          <el-form label-position="top">
            <el-form-item label="授权来源">
              <el-input v-model.trim="form.source" maxlength="48" placeholder="如 enterprise" />
            </el-form-item>
            <el-form-item label="线路别名">
              <el-select v-model="form.lines" multiple filterable allow-create default-first-option placeholder="输入别名后回车，如 office" />
              <small>每个号码只登记一个别名。使用字母开头，不填写手机号。</small>
            </el-form-item>
            <el-form-item label="有效期（秒）">
              <el-input-number v-model="form.ttl" :min="30" :max="300" />
            </el-form-item>
          </el-form>
          <el-button type="primary" :disabled="!dirty || busy" @click="save">保存配置</el-button>
          <el-button :disabled="!dirty" @click="reset">还原</el-button>
        </article>
        <article>
          <div class="title"><h3>渠道回调</h3><el-tag :type="ready?'success':'info'">{{ ready?'已配置密钥':'未配置密钥' }}</el-tag></div>
          <p>在企业授权服务中配置以下 POST 地址，用 X-Sms-Key 请求头提供密钥。</p>
          <code>{{ endpoint }}</code>
          <p>渠道必须原样返回请求编号、来源、线路、平台与场景，只提交验证结果。不要转发短信正文或验证码。</p>
          <el-button :disabled="dirty || busy" @click="rotate">{{ ready?'轮换密钥':'生成密钥' }}</el-button>
          <p class="hint">首次启用请先保存线路，再生成密钥。更换来源前先停用服务。</p>
        </article>
      </section>
      <article>
        <div class="title"><h3>近期验证</h3><small>最近 100 条 · {{ rows.length }} 条记录</small></div>
        <el-table :data="rows" empty-text="暂无验证请求" size="small">
          <el-table-column label="发起时间" min-width="165"><template #default="{row}">{{ new Date(row.created*1000).toLocaleString() }}</template></el-table-column>
          <el-table-column prop="reference" label="请求前缀" min-width="100" />
          <el-table-column prop="source" label="来源" />
          <el-table-column prop="line" label="线路" />
          <el-table-column prop="platform" label="平台" />
          <el-table-column prop="scene" label="场景" />
          <el-table-column prop="device" label="发起设备" min-width="110" />
          <el-table-column label="状态" min-width="100"><template #default="{row}">
            <el-tag :type="states[row.status]?.[1] || 'info'">{{ states[row.status]?.[0] || '未知' }}</el-tag>
          </template></el-table-column>
        </el-table>
      </article>
    </template>
    <el-dialog v-model="showKey" title="请立即保存渠道密钥" width="min(480px,90vw)" @closed="secret=''">
      <p>仅显示本次。请保存在企业密钥管理系统中。</p><code>{{ secret }}</code>
      <template #footer><el-button type="primary" @click="showKey=false">已保存，关闭</el-button></template>
    </el-dialog>
  </main>
</template>

<script setup>
// Vue 管理草稿与服务端状态，密钥仅暂存在当前弹窗，禁止写入本地存储。
import { ref, computed, onMounted } from 'vue'
import axios from 'axios' // 复用管理端同源 JWT 鉴权。
import { ElMessageBox, ElMessage } from 'element-plus' // 配置变化会撤销待处理验证，先明确提示。
import { getJwt } from '../auth'

const url='/api/admin/settings/sms'
const endpoint=location.origin+'/api/sms/results'
const form=ref({}), saved=ref(''), rows=ref([]), busy=ref(false), loaded=ref(false)
const ready=ref(false), secret=ref(''), showKey=ref(false), error=ref('')
const dirty=computed(()=>loaded.value && JSON.stringify(form.value)!==saved.value)
const states={pending:['待确认','warning'], verified:['已验证','success'], consumed:['已消费','success'],
  conflict:['冲突待核对','danger'], manual:['转人工','warning'], denied:['已拒绝','danger'], expired:['已过期','info'], cancelled:['已撤销','info']}
const reset=()=>{form.value=JSON.parse(saved.value)}
const options=()=>({headers:{Authorization:'Bearer '+getJwt()}})
async function refresh(action){
  busy.value=true
  error.value=''
  try{
    if(action==='save') await axios.put(url,form.value,options())
    if(action==='rotate'){
      const {data}=await axios.post(url+'/rotate',{},options())
      secret.value=data.key
      showKey.value=true
    }
    const {data}=await axios.get(url,options())
    saved.value=JSON.stringify(data.policy)
    reset()
    rows.value=data.records
    ready.value=data.ready
    loaded.value=true
    if(action==='save') ElMessage.success('配置已生效')
  }catch(e){
    const detail=e.response?.data?.detail
    error.value=typeof detail==='string'?detail:'操作失败，请检查别名格式、有效期和管理员权限。'
  }finally{busy.value=false}
}
async function confirmChange(action){
  try{
    await ElMessageBox.confirm('修改配置或轮换密钥会撤销未消费的验证请求。轮换后旧密钥立即失效。','确认变更',{type:'warning'})
  }catch{return}
  await refresh(action)
}
const save=()=>confirmChange('save')
const rotate=()=>confirmChange('rotate')
onMounted(()=>refresh())
</script>

<style scoped>
.sms{max-width:1180px;margin:auto;display:grid;gap:18px;color:#172d45}
header,.title{display:flex;align-items:center;justify-content:space-between;gap:12px}
h2,h3,p{margin:0}h2{font-size:22px}h3{font-size:16px}
p,small{color:#61758a;line-height:1.75}p{font-size:14px;margin:8px 0 14px}
section{display:grid;grid-template-columns:1fr 1fr;gap:18px}
article{background:white;border:1px solid #e0e8f0;border-radius:14px;padding:22px;min-width:0}
.title{margin-bottom:18px}code{display:block;overflow-wrap:anywhere;background:#f1f6fb;border-radius:8px;padding:14px;user-select:all}
.hint{font-size:13px;margin-top:18px}
@media(max-width:800px){section{grid-template-columns:1fr}article{padding:16px}}
</style>
