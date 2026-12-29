<template>
  <el-button @click="open">应用市场</el-button>
  <el-drawer v-model="visible" title="应用市场" size="min(900px, 96vw)" append-to-body>
    <div v-loading="busy">
      <el-alert type="info" :closable="false" title="仅发布经过审核的代码。先选择设备并安装，确认已安装后再登记调度应用。" />
      <div class="bar">
        <el-button type="primary" @click="file.click()">上传应用</el-button>
        <input ref="file" type="file" hidden accept=".enplugin" @change="upload">
        <el-button @click="browse">浏览授权应用</el-button>
        <el-button @click="reload">刷新状态</el-button>
      </div>
      <el-input v-model="keyword" clearable placeholder="搜索应用名称或编号" aria-label="搜索应用" />
      <template v-if="remote">
        <h3>官方应用中心</h3>
        <el-empty v-if="!official.length" description="没有匹配的授权应用" />
        <div v-for="item in official" :key="item.id" class="bar">
          <strong>{{ item.name }}</strong>
          <el-select :model-value="item.sha" :aria-label="item.name+' 授权版本'" style="width:150px" @change="choices['remote:'+item.id]=$event">
            <el-option v-for="v in item.versions" :key="v.sha" :value="v.sha" :label="'v'+v.version" />
          </el-select>
          <el-button :disabled="library.items.some(x=>x.sha===item.sha)" @click="acquire(item)">{{ library.items.some(x=>x.sha===item.sha) ? '已添加' : '添加到企业库' }}</el-button>
        </div>
      </template>
      <div class="bar">
        <strong>企业应用套件</strong>
        <el-button :disabled="!library.items.length" @click="startSuite">发布套件</el-button>
      </div>
      <el-select v-model="device" @change="localChoices={}" placeholder="选择执行设备" filterable style="max-width:300px">
        <el-option v-for="id in library.devices" :key="id" :value="id" />
      </el-select>
      <ApplicationReleases :device="device" />
      <p v-if="!library.devices.length">请先为执行设备配置更新密钥。</p>
      <p v-if="!suites.length">从企业库选择应用版本，组合成可重复使用的工作流模板。</p>
      <article v-for="suite in suites" :key="suite.digest" class="suite">
        <strong>{{ suite.name }} · v{{ suite.version }}</strong>
        <small>{{ suite.templates.map(t=>t.name).join('、') }}</small>
        <div v-for="item in suite.packages" :key="item.sha" class="dependency">
          <span>{{ item.name }} · v{{ item.version }}</span>
          <span>{{ device ? state(item) : '未选择设备' }}</span>
        </div>
        <el-button :disabled="!device" @click="suiteAction(suite,'install')">安装依赖</el-button>
        <el-button type="primary" plain :disabled="!device || suite.packages.some(p=>state(p)!=='已安装')"
          @click="suiteAction(suite,'register')">登记整套应用</el-button>
      </article>
      <el-dialog v-model="editing" append-to-body title="发布企业套件" width="min(660px, 94vw)" :close-on-click-modal="false">
        <div class="suite-title">
          <el-input v-model="draft.name" placeholder="套件名称" aria-label="套件名称" maxlength="80" />
          <el-input v-model="draft.version" placeholder="版本 1.0.0" aria-label="套件版本" />
        </div>
        <p>选择企业库中的固定版本。清空前置步骤即可并行，多选则等待全部成功。发布后只能新增版本。</p>
        <article v-for="(t,index) in draft.templates" :key="index" class="suite">
          <div class="dependency">
            <el-input v-model="t.name" maxlength="80" placeholder="工作流模板名称" aria-label="工作流模板名称" />
            <el-button v-if="draft.templates.length>1" link type="danger" @click="draft.templates.splice(index,1)">移除模板</el-button>
          </div>
          <div v-for="(step,i) in t.steps" :key="i" class="suite-step">
            <span>{{ i+1 }}</span>
            <el-select v-model="step.sha" filterable placeholder="选择应用及版本">
              <el-option v-for="item in library.items" :key="item.sha" :value="item.sha"
                :label="item.name+' · v'+item.version+' · '+item.id" />
            </el-select>
            <el-select v-if="i" v-model="step.after" multiple clearable placeholder="无前置步骤">
              <el-option v-for="n in i" :key="n" :value="n" :label="'步骤 '+n" />
            </el-select>
          </div>
          <el-button size="small" :disabled="t.steps.length>=32" @click="t.steps.push({sha:'',after:[t.steps.length]})">添加步骤</el-button>
          <el-button size="small" :disabled="t.steps.length<=2" @click="t.steps.pop()">移除末步</el-button>
        </article>
        <el-button :disabled="draft.templates.length>=12" @click="addTemplate">添加模板</el-button>
        <template #footer>
          <el-button @click="editing=false">取消</el-button>
          <el-button type="primary" :loading="busy" @click="publishSuite">确认发布</el-button>
        </template>
      </el-dialog>
      <h3>企业应用库</h3>
      <el-table :data="local" row-key="id" empty-text="没有匹配的应用">
        <el-table-column label="应用" min-width="190">
          <template #default="{row}"><strong>{{ row.name }}</strong><br>{{ row.id }}</template>
        </el-table-column>
        <el-table-column label="选择版本" width="158">
          <template #default="{row}">
            <el-select :model-value="row.sha" :aria-label="row.name+' 企业版本'" @change="localChoices[row.id]=$event">
              <el-option v-for="v in row.versions" :key="v.sha" :value="v.sha" :label="'v'+v.version" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="设备状态" width="110">
          <template #default="{row}"><el-tag :type="state(row)==='已安装'?'success':'info'">{{ state(row) }}</el-tag>
            <small v-if="row.target && row.target.sha!==row.sha">目标 v{{ row.target.version }}</small></template>
        </el-table-column>
        <el-table-column label="操作" min-width="165">
          <template #default="{row}">
            <el-button link type="primary" :disabled="!library.devices.includes(device) || state(row)==='等待设备' || state(row)==='已安装'" @click="install(row)">{{ row.target && row.target.sha!==row.sha ? '切换版本' : '安装此版本' }}</el-button>
            <el-button link :disabled="state(row)!=='已安装'" @click="register(row)">登记应用</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>
  </el-drawer>
</template>

<script setup>
import ApplicationReleases from './ApplicationReleases.vue'
// Vue 的计算属性将授权列表和本地库分别聚合，设备切换时重新选择目标版本。
import { computed, ref } from 'vue'
// Element Plus 负责显示安装确认和服务端错误。
import { ElMessage, ElMessageBox } from 'element-plus'
import { pluginRequest, createApp } from '../api'

const emit = defineEmits(['refresh'])
const visible = ref(false), busy = ref(false), file = ref(), device = ref('')
const library = ref({items:[], devices:[], targets:[]}), remote = ref(null)
const state = row => library.value.targets.find(t => t.device===device.value && t.sha===row.sha)?.state || '未分配'

const keyword = ref(''), choices = ref({}), localChoices = ref({})
// 同一应用的历史版本可能改过名。先聚合再搜索，避免搜索后丢失设备当前目标。
function groupVersions(items, enterprise) {
  const groups = new Map()
  for (const item of items) {
    if (!groups.has(item.id)) groups.set(item.id, [])
    groups.get(item.id).push(item)
  }
  const result = []
  for (const [id, versions] of groups) {
    if (!versions.some(v => (v.name+' '+id).toLowerCase().includes(keyword.value.trim().toLowerCase()))) continue
    // 应用协议要求三段数字版本，数值排序保证 1.10.0 排在 1.9.0 前。
    versions.sort((a,b) => b.version.localeCompare(a.version,'en',{numeric:true}))
    const target = enterprise && versions.find(v => state(v)!=='未分配')
    const sha = enterprise ? localChoices.value[id] : choices.value['remote:'+id]
    const selected = versions.find(v => v.sha===sha) || target || versions[0]
    result.push({...selected, versions, target})
  }
  return result
}
const official = computed(() => groupVersions(remote.value || [], false))
const local = computed(() => groupVersions(library.value.items, true))

const suites=ref([]), editing=ref(false), draft=ref({templates:[]})
function addTemplate() {
  draft.value.templates.push({name:'',steps:[{sha:'',after:[]},{sha:'',after:[1]}]})
}
function startSuite() {
  draft.value={name:'',version:'1.0.0',templates:[]}
  addTemplate()
  editing.value=true
}
function publishSuite() {
  const data=draft.value
  if (!data.name.trim() || !/^\d+\.\d+\.\d+$/.test(data.version) ||
      data.templates.some(t=>!t.name.trim() || t.steps.some(s=>!s.sha))) {
    return ElMessage.warning('请填写名称、三段数字版本和每一步的安装包')
  }
  return perform(async()=>{
    await pluginRequest('/suites',data)
    editing.value=false
    ElMessage.success('套件已发布，可在任务管理中选择模板')
    await refresh()
  })
}
function suiteAction(suite,action) {
  // 确认框出现后使用同一设备快照，避免切换下拉框后误下发。
  const target=device.value
  return perform(async()=>{
    const install=action==='install'
    await ElMessageBox.confirm((install?'下发依赖到 ':'登记已安装应用，设备 ')+target+' · '+suite.name+' v'+suite.version+'？')
    const result=await pluginRequest('/suites/'+suite.digest+'/'+action+'?device='+encodeURIComponent(target),{})
    if (!install) emit('refresh')
    ElMessage.success(install?'已下发 '+result.assigned+' 个安装任务，请稍后刷新状态':'已新增 '+result.created+' 个应用')
    await refresh()
  })
}

async function perform(fn) {
  busy.value = true
  try { await fn() }
  catch (e) {
    if (!['cancel','close'].includes(e)) ElMessage.error(Array.isArray(e.response?.data?.detail) ? '请检查版本格式和步骤配置' : e.response?.data?.detail || e.message || '操作失败')
  } finally { busy.value = false }
}
async function refresh() {
  library.value = await pluginRequest('')
  suites.value = await pluginRequest('/suites')
  if (!library.value.devices.includes(device.value)) device.value = ''
}
function reload() { return perform(refresh) }
function open() { visible.value = true; remote.value = null; keyword.value = ''; localChoices.value = {}; choices.value = {}; reload() }
function browse() { return perform(async () => { remote.value = await pluginRequest('/catalog') }) }
function upload(event) {
  const pack = event.target.files[0]
  event.target.value = ''
  if (!pack) return
  return perform(async () => {
    await ElMessageBox.confirm('确认将经过审核的 ' + pack.name + ' 发布到当前应用库？')
    await pluginRequest('/publish', pack)
    await refresh()
  })
}
function acquire(row) {
  return perform(async () => { await pluginRequest('/import/' + row.sha, {}); await refresh() })
}
function install(row) {
  const selectedDevice = device.value
  return perform(async () => {
    await ElMessageBox.confirm('将 ' + selectedDevice + ' 上的 ' + row.name + ' 切换至 ' + row.version + '？')
    await pluginRequest('/assign', {device: selectedDevice, sha: row.sha})
    await refresh()
    ElMessage.success('已下发，请在设备空闲后刷新状态')
  })
}
function register(row) {
  return perform(async () => {
    await createApp({job_name:row.id, display_name:row.name, enabled:true})
    emit('refresh')
    ElMessage.success('已登记，请仅向已安装此应用的设备派发任务')
  })
}
</script>
<style scoped>
.suite {margin:14px 0;padding:16px;border:1px solid #e1e7f0;border-radius:14px;background:#f8faff}
.dependency,.suite-step,.suite-title {display:grid;align-items:center;gap:10px;margin:12px 0;grid-template-columns:minmax(0,1fr) auto}
.dependency {font-size:13px;color:#53627a}
.suite-title {grid-template-columns:2fr 1fr}
.suite-step {grid-template-columns:20px minmax(0,3fr) minmax(0,2fr)}
@media(max-width:530px){.suite-step {grid-template-columns:20px minmax(0,1fr)} .suite-step .el-select {grid-column:2}}

.bar {display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:20px 0}
small {display:block;color:#53627a;margin-top:4px}
h3 {margin:26px 0 14px}
</style>