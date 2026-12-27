<!-- 用有序步骤表达依赖图。只允许引用前面的步骤，界面与服务端共同排除循环依赖。 -->
<template>
  <el-button @click="open">创建工作流</el-button>
  <el-drawer v-model="visible" append-to-body destroy-on-close title="创建工作流" size="min(700px, 96vw)"
    :close-on-click-modal="false" :close-on-press-escape="!saving" :show-close="!saving">
    <el-form v-loading="busy" label-position="top" :disabled="saving" @submit.prevent>
      <el-form-item label="工作流模板">
        <el-select v-model="selected" filterable clearable placeholder="自由编排或选择已发布模板" @change="applyTemplate">
          <el-option v-for="t in templates" :key="t.key" :value="t.key"
            :label="t.suite+' · v'+t.version+' / '+t.name" />
        </el-select>
      </el-form-item>
      <el-alert v-if="missing" type="warning" :closable="false" title="模板有未登记或已停用的应用，请先在应用市场完成套件登记。" />
      <el-form-item label="任务组名称" required>
        <el-input v-model="name" maxlength="255" placeholder="例如，商品素材并行预检" />
      </el-form-item>
      <p>前置步骤全部成功后才会执行。留空可并行运行，各步骤独立填写参数。</p>
      <el-empty v-if="!busy && !apps.length" description="请先在应用市场安装并登记插件" />
      <section v-for="(step,i) in steps" :key="i">
        <header><strong>步骤 {{ i+1 }}</strong>
          <el-button v-if="!selected && i===steps.length-1 && i>1" link type="danger" @click="steps.pop()">移除末步</el-button>
        </header>
        <el-form-item label="执行应用" required>
          <el-select v-model="step.job" :disabled="!!selected" filterable placeholder="选择已登记的插件">
            <el-option v-for="app in apps" :key="app.job_name" :value="app.job_name" :label="app.display_name || app.job_name" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="i" label="前置步骤">
          <el-select v-model="step.after" :disabled="!!selected" multiple clearable placeholder="无依赖，可并行执行">
            <el-option v-for="n in i" :key="n" :value="n" :label="'步骤 '+n" />
          </el-select>
        </el-form-item>
        <el-form-item label="执行设备">
          <el-select v-model="step.device" filterable clearable placeholder="自动匹配已安装所选版本的设备">
            <el-option v-for="d in devices" :key="d.device_id" :value="d.device_id" :label="d.display_name || d.device_id" />
          </el-select>
        </el-form-item>
        <PluginFields v-if="step.job" :key="selected+step.job" :locked-version="step.version" :ref="el=>fields[i]=el" :job="step.job" :defaults="defaults(step.job)" />
      </section>
      <el-button v-if="!selected" :disabled="steps.length>=32" @click="add">添加步骤</el-button>
    </el-form>
    <template #footer>
      <el-button :disabled="saving" @click="visible=false">取消</el-button>
      <el-button type="primary" :loading="saving" :disabled="busy || !apps.length || missing" @click="submit">创建并排队</el-button>
    </template>
  </el-drawer>
</template>

<script setup>
// Vue 的响应式引用维护草稿，表单组件引用仅供提交时读取当前校验结果。
import { computed, ref } from 'vue'
// Element Plus 统一展示字段错误和服务端返回的设备版本冲突。
import { ElMessage } from 'element-plus'
import { pluginRequest, createWorkflow, listApps, listDevices } from '../api'
import PluginFields from './PluginFields.vue'

const emit = defineEmits(['created'])
const visible=ref(false), busy=ref(false), saving=ref(false), name=ref('')
const apps=ref([]), devices=ref([]), steps=ref([])
const fields=[]
const templates=ref([]), selected=ref('')
const missing=computed(()=>!!selected.value && steps.value.some(s=>!apps.value.some(a=>a.job_name===s.job)))
function applyTemplate() {
  // 复制结构而非复用草稿，切换模板时不能携带上一套业务参数。
  const template=templates.value.find(t=>t.key===selected.value)
  name.value=template?.name || ''
  steps.value=template ? template.steps.map(s=>({job:s.job,after:s.after,version:s.version,device:''})) : []
  if (!template) { add(); add() }
}
const defaults = job => JSON.stringify(apps.value.find(a=>a.job_name===job)?.default_payload || {})
function add() {
  // 默认串行。用户清空前置步骤后即可创建并行分支，也可以多选形成汇合点。
  const n=steps.value.length
  steps.value.push({job:'',device:'',after:n?[n]:[]})
}
async function open() {
  if (busy.value || saving.value) return
  visible.value=true
  busy.value=true
  name.value=''
  selected.value=''
  templates.value=[]
  apps.value=[]
  steps.value=[]
  add()
  add()
  try {
    const [catalog, fleet]=await Promise.all([listApps({enabled_only:true}),listDevices({enabled_only:true})])
    apps.value=catalog.filter(a=>a.job_name.startsWith('plugin_'))
    devices.value=fleet
    try { templates.value=await pluginRequest('/forms/templates/list') }
    catch { ElMessage.warning('模板暂时无法加载，仍可自由编排') }
  } catch { ElMessage.error('无法加载应用和设备，请重新打开工作流') }
  finally { busy.value=false }
}
async function submit() {
  if (saving.value) return
  if (!name.value.trim()) return ElMessage.warning('请填写任务组名称')
  saving.value=true
  try {
    const plan=steps.value.map((s,i)=>{
      if (!s.job || !fields[i]) throw Error('请选择步骤 '+(i+1)+' 的应用')
      try { return {job:s.job,after:s.after,device:s.device,payload:fields[i].payload(s.device?[s.device]:[])} }
      catch (error) { throw Error('步骤 '+(i+1)+' · '+error.message) }
    })
    const result=await createWorkflow({template:selected.value || '',name:name.value.trim(),steps:plan})
    visible.value=false
    emit('created',result.workflow_id)
    ElMessage.success('工作流已创建')
  } catch (error) {
    const detail=error.response?.data?.detail
    ElMessage.error(typeof detail==='string'?detail:error.message)
  } finally { saving.value=false }
}
</script>

<style scoped>
section { padding: 18px 20px 2px; margin-bottom: 16px; border: 1px solid #e1e7f0; border-radius: 14px; }
header { display:flex; align-items:center; justify-content:space-between; margin-bottom:16px; color:#315bff; }
p { color:#53627a; line-height:1.7; font-size:14px; }
</style>
