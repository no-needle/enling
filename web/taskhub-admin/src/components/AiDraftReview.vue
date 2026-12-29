<!-- 先向同源网关预览草稿，再由登录用户确认。关闭窗口不改变草稿，也不触发提交。 -->
<template>
  <el-button @click="open">审批 AI 草稿</el-button>
  <el-button :loading="connecting" @click="connect">复制助手委托</el-button>
  <el-dialog v-model="visible" title="审批 AI 草稿" width="min(520px, 94vw)" append-to-body
    :close-on-click-modal="false" :show-close="!busy" :close-on-press-escape="!busy">
    <template v-if="taskId">
      <el-result icon="success" :title="receipt.deduplicated ? '已找到原任务，未重复提交' : '任务已提交'" :sub-title="taskId" />
      <p v-if="receipt.target">原审批目标 {{ receipt.target.channel }} / {{ receipt.target.shop }} / {{ receipt.target.account_name }}</p>
      <p>可在任务列表按任务编号查询执行进度。</p>
    </template>
    <template v-else>
      <label for="ai-draft-id">草稿编号</label>
      <el-input id="ai-draft-id" v-model.trim="id" placeholder="粘贴助手返回的草稿编号"
        :disabled="busy || !!preview || uncertain" @input="check=null" @keyup.enter="!preview && review()" />
      <template v-if="check">
        <el-alert :title="check.check" type="info" :closable="false" />
        <p v-if="check.record_id">记录 {{ check.record_id }}</p>
        <p v-if="check.preflight_id">预检任务 {{ check.preflight_id }}</p>
        <el-button v-if="check.retry || !check.preflight_id" :loading="busy" @click="review(true)">读取商品并预检</el-button>
      </template>
      <template v-if="preview">
        <h3>{{ preview.record_id ? '飞书商品准备 → 抖店正式上架' : '飞书记录筛选' }}</h3>
        <p>审批人 {{ preview.username }} · 立即执行一次 · 自动分配设备</p>
        <p>有效期至 {{ new Date(preview.created + 1800000).toLocaleString() }}</p>
        <template v-if="preview.record_id">
          <el-descriptions :column="1" border size="small">
            <el-descriptions-item v-for="(value,key) in preview.product" :key="key" :label="key">
              <span style="overflow-wrap:anywhere">{{ value }}</span>
            </el-descriptions-item>
          </el-descriptions>
          <el-button :disabled="busy || uncertain" @click="review(true)">更新商品预检</el-button>
          <p>请核对飞书原表中的各规格价格和素材。审批后如商品数据变化，将停止派发。</p>
          <el-select v-model="selection" placeholder="选择店铺和上架账号" :disabled="busy || uncertain" @change="checked=false">
            <el-option v-for="(item,index) in targets" :key="index" :value="index"
              :label="[item.channel,item.shop,item.account_name].join(' / ')" />
          </el-select>
          <el-alert type="warning" :closable="false" :title="targets.length ? '商品准备成功后将自动正式上架，不再二次确认。请先核实飞书记录及目标店铺。' : '没有可用的抖店及启用账号，请先配置。'" />
        </template>
        <template v-else>
          <strong>筛选条件</strong>
          <pre>{{ preview.filter }}</pre>
          <el-alert title="请核对筛选范围，条件可能匹配全表。确认后将创建真实任务。" type="warning" :closable="false" />
        </template>
        <el-checkbox v-model="checked" :disabled="busy || uncertain || (!!preview.record_id && !targets[selection])">
          {{ preview.record_id ? '已核对商品和店铺，同意正式发布' : '已核对筛选范围和执行方式' }}
        </el-checkbox>
      </template>
    </template>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <template #footer>
      <el-button :disabled="busy" @click="visible=false">{{ taskId || uncertain ? '关闭' : '取消' }}</el-button>
      <el-button v-if="uncertain" :loading="busy" @click="recover">重新查询回执</el-button>
      <el-button v-if="!taskId && !uncertain" type="primary" :disabled="!id || (!!preview && !checked)" :loading="busy"
        @click="review()">{{ preview?.record_id ? '确认正式上架' : preview ? '确认并创建任务' : check ? '刷新预检' : '预览草稿' }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
// Vue 的 ref 保存本次弹窗状态；axios 使用同源请求，凭据沿用后台当前用户。
import { ref } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus' // 仅提示委托复制状态，不在页面展示完整凭据。
import { getJwt } from '../auth'

const emit = defineEmits(['created'])
const connecting = ref(false)
async function connect() {
  connecting.value = true
  try {
    const { data } = await axios.post('/api/admin/ai-delegation', {}, {
      headers: { Authorization: 'Bearer ' + getJwt() }, timeout: 10000
    })
    if (!data.token) throw new Error()
    await navigator.clipboard.writeText(data.token)
    ElMessage.success('已复制 30 分钟助手委托，同账号旧委托已失效。仅粘贴到本机启动终端，请勿发到聊天中。')
  } catch {
    ElMessage.error('复制失败，请检查登录、网关密钥及浏览器剪贴板权限。')
  } finally {
    connecting.value = false
  }
}

function recover() {
  // 回查只执行预览。若尚未提交，必须重新勾选并由用户决定是否继续。
  preview.value = null
  checked.value = uncertain.value = false
  review()
}
const checked = ref(false)
const check = ref(null), receipt = ref({})
const targets = ref([]), selection = ref(null)
const visible = ref(false), busy = ref(false), uncertain = ref(false)
const id = ref(''), preview = ref(null), error = ref(''), taskId = ref('')

function open() {
  check.value = null
  checked.value = false
  id.value = error.value = taskId.value = ''
  preview.value = null
  uncertain.value = false
  visible.value = true
}

async function review(preflight = false) {
  if (busy.value || uncertain.value || taskId.value) return
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(id.value)) {
    error.value = '请粘贴完整的草稿编号'
    return
  }
  const confirming = !!preview.value && !preflight
  if (confirming && !checked.value) return
  busy.value = true
  error.value = ''
  try {
    const body = preflight ? { action: 'preflight', previous: check.value?.preflight_id || preview.value?.preflight_id }
      : confirming ? { action: 'confirm', preview: preview.value } : { action: 'preview' }
    if (confirming && preview.value.record_id) {
      body.action = 'publish'
      body.target = targets.value[selection.value]
    }
    const { data } = await axios.post('/api/admin/ai-drafts/' + id.value, body,
      { timeout: 30000, headers: { Authorization: 'Bearer ' + getJwt() } })
    if (confirming || data.task_id) {
      if (!data.task_id) throw new Error()
      taskId.value = data.task_id
      receipt.value = data
      emit('created')
    } else if (data.check || (preflight && data.preflight_id)) {
      check.value = {check:'预检已提交，稍后刷新查看结果', ...data}
      preview.value = null
      checked.value = false
      if (preflight) emit('created')
    } else if (data.draft_id === id.value) {
      check.value = null
      const { targets: options = [], ...snapshot } = data
      selection.value = null
      targets.value = options
      preview.value = snapshot
    }
    else throw new Error()
  } catch (e) {
    // 响应丢失时任务可能已经入队。关闭重试入口，引导用户回查工作流。
    uncertain.value = confirming
    const detail = e.response?.data?.detail
    error.value = typeof detail === 'string' ? detail : confirming
      ? '结果未知，请按工作流 AI-' + id.value + ' 核对，勿重复提交。' : '预览失败，请检查登录状态和网关。'
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
pre { white-space: pre-wrap; overflow-wrap: anywhere; padding: 12px; background: var(--el-fill-color-light); }
.el-alert { margin-top: 12px; overflow-wrap: anywhere; }
</style>
