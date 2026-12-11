<!-- 设备页的托管更新弹窗。按网关部署方式填写目标，通过轮询读取持久化批次进度。 -->
<template>
  <el-button @click="open">更新并重启</el-button>
  <el-dialog
    v-model="visible"
    title="更新并重启"
    width="min(720px, 94vw)"
    append-to-body
    destroy-on-close
    class="managed-update-dialog"
    @closed="stopRefresh"
  >
    <div class="update-body">
      <el-alert
        v-if="deployment.mode === 'disabled'"
        type="warning"
        :closable="false"
        show-icon
        title="Server 未启用托管更新"
        description="Docker 部署需配置 TASKHUB_UPDATE_DOCKER_KEY 并启动宿主机更新代理；Windows 部署需配置 TASKHUB_UPDATE_RESTART_TASK。"
      />
      <section v-else-if="isDocker" class="update-section">
        <header class="section-head">
          <span class="section-title">Server</span>
          <el-tag size="small" type="info">Docker</el-tag>
          <el-tag size="small" :type="deployment.agentOnline ? 'success' : 'warning'">
            {{ deployment.agentOnline ? '宿主机代理在线' : hostUpdateRunning ? '等待宿主机回报' : '宿主机代理离线' }}
          </el-tag>
          <code v-if="deployment.revision" class="target-code" :title="deployment.revision">
            运行版本 {{ deployment.revision.slice(0, 12) }}
          </code>
        </header>
        <p class="empty-hint">宿主机更新代理使用本机配置的仓库和 Compose 构建镜像，重建网关和管理端。</p>
        <el-alert
          v-if="!busy && !deployment.revision"
          type="warning"
          :closable="false"
          show-icon
          class="progress-alert"
          title="请先部署带 Git 版本标识的 Server 镜像。"
        />
      </section>
      <p v-if="restoreConfigOnRefresh && !refreshError" class="empty-hint">正在读取 Server 更新配置…</p>

      <!-- 配置：未在跑维护时展示 -->
      <el-form v-if="!busy && !restoreConfigOnRefresh && (isWindows || isDocker)"
        label-position="top" class="update-form" @submit.prevent>
        <el-alert
          v-if="isWindows"
          type="info"
          :closable="false"
          show-icon
          class="field-tip"
          title="请填写 Windows 任务计划程序里用于重启 Server 或 Worker 的任务名，并与各机器的 TASKHUB_UPDATE_RESTART_TASK 保持一致。"
        />
        <section v-if="isWindows" class="update-section">
          <header class="section-head">
            <span class="section-title">Server</span>
            <span class="section-hint">网关本机代码目录与 Windows 重启任务名</span>
          </header>
          <el-row :gutter="16">
            <el-col :xs="24" :sm="12">
              <el-form-item label="代码目录">
                <el-input v-model.trim="server.path" :placeholder="DEFAULT_CODE_PATH" clearable />
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="12">
              <el-form-item>
                <template #label>
                  <span class="label-with-tip">
                    重启计划任务
                    <el-tooltip :content="restartTaskTip" placement="top" :show-after="200">
                      <el-icon class="tip-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                </template>
                <el-input v-model.trim="server.service" placeholder="TaskHub Server Restart" clearable />
              </el-form-item>
            </el-col>
          </el-row>
        </section>

        <section class="update-section">
          <header class="section-head">
            <span class="section-title">Worker</span>
            <span class="section-hint">勾选后为每台填写代码目录与 Windows 重启任务名</span>
          </header>
          <el-form-item label="一同更新">
            <el-select
              v-model="selected"
              multiple
              filterable
              collapse-tags
              collapse-tags-tooltip
              placeholder="选择要一并更新的设备"
              style="width: 100%"
            >
              <el-option
                v-for="device in devices.filter((item) => item.enabled)"
                :key="device.device_id"
                :label="device.display_name || device.device_id"
                :value="device.device_id"
              />
            </el-select>
          </el-form-item>

          <div v-if="selected.length" class="worker-list">
            <div v-for="id in selected" :key="id" class="worker-row">
              <div class="worker-id">{{ id }}</div>
              <el-row :gutter="12">
                <el-col :xs="24" :sm="12">
                  <el-form-item label="代码目录">
                    <el-input
                      v-model.trim="configFor(id).path"
                      :placeholder="DEFAULT_CODE_PATH"
                      clearable
                    />
                  </el-form-item>
                </el-col>
                <el-col :xs="24" :sm="12">
                  <el-form-item>
                    <template #label>
                      <span class="label-with-tip">
                        重启计划任务
                        <el-tooltip :content="restartTaskTip" placement="top" :show-after="200">
                          <el-icon class="tip-icon"><QuestionFilled /></el-icon>
                        </el-tooltip>
                      </span>
                    </template>
                    <el-input v-model.trim="configFor(id).service" clearable />
                  </el-form-item>
                </el-col>
              </el-row>
            </div>
          </div>
          <p v-if="!selected.length" class="empty-hint">未选 Worker 时只更新并重启 Server。</p>
          <p v-else-if="isDocker" class="empty-hint">先更新所选 Worker，再重建 Server。版本核验通过后恢复领单。</p>
        </section>
      </el-form>

      <!-- 进度：维护进行中或刚结束有阶段信息时展示 -->
      <section v-if="state.phase" class="update-section progress-section">
        <header class="section-head">
          <span class="section-title">进度</span>
          <el-tag size="small" :type="phaseTagType">{{ labels[state.phase] || state.phase }}</el-tag>
          <code v-if="state.target" class="target-code">{{ state.target.slice(0, 12) }}</code>
        </header>

        <el-alert
          v-if="state.error"
          :title="state.error"
          type="error"
          :closable="false"
          show-icon
          class="progress-alert"
        />
        <p v-if="state.server_mode === 'docker' && state.phase === 'server_restart'" class="empty-hint">
          构建镜像和重建服务可能需要几分钟，连接恢复后本页会自动读取进度。
        </p>

        <div v-if="state.running_tasks?.length" class="status-block">
          <div class="status-label">等待结束的任务</div>
          <ul class="status-list">
            <li v-for="task in state.running_tasks" :key="task.task_id" class="status-item">
              <span class="status-main">
                {{ task.consumer || '未知设备' }} · {{ task.task_id }}
              </span>
              <el-button
                v-if="task.lease_expired && (state.phase === 'drain' || state.phase === 'blocked' && state.resume_phase === 'drain')"
                link
                type="warning"
                :disabled="saving"
                @click="confirmStopped(task)"
              >
                确认已停止
              </el-button>
            </li>
          </ul>
        </div>

        <div v-if="Object.keys(state.workers || {}).length" class="status-block">
          <div class="status-label">Worker 状态</div>
          <ul class="status-list">
            <li v-for="(worker, id) in state.workers" :key="id" class="status-item">
              <span class="status-main">
                <strong>{{ id }}</strong>
                · {{ worker.status }}
                · {{ worker.online ? '在线' : '离线' }}
                <code v-if="worker.reported_version"> · {{ worker.reported_version.slice(0, 12) }}</code>
              </span>
              <span v-if="worker.error" class="status-error">{{ worker.error }}</span>
            </li>
          </ul>
        </div>
      </section>

      <el-alert
        v-if="refreshError"
        :title="refreshError"
        type="warning"
        :closable="false"
        show-icon
        class="progress-alert"
      />
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button v-if="canAbort" :disabled="saving" @click="submit('abort')">结束维护</el-button>
        <el-button v-if="state.phase === 'blocked'" :loading="saving" @click="submit('retry')">重试</el-button>
        <el-button v-if="!busy" type="primary" :loading="saving" :disabled="!canStart" @click="start">
          暂停领单并更新
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
// Vue 的响应式状态驱动部署方式与进度展示，卸载钩子负责停止轮询。
import { computed, onUnmounted, reactive, ref, watch } from 'vue'
// Element Plus 提供配置提示图标、提交错误消息和维护操作确认框。
import { QuestionFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
// 管理端 API 封装已有的登录认证和托管更新请求。
import { managedUpdate } from '../api'

defineProps({ devices: { type: Array, required: true } })

/** 部署机统一仓库路径；输入框可清空，空路径提交前仍会校验。 */
const DEFAULT_CODE_PATH = String.raw`D:\waai_automation`

/** 表单项旁问号与顶部说明共用，避免和业务「计划任务」混淆。 */
const restartTaskTip = '填写 Windows 任务计划程序里的任务名，并与本机 TASKHUB_UPDATE_RESTART_TASK 保持一致。更新代码后，系统通过 schtasks /Run 执行该任务。'
const visible = ref(false)
const saving = ref(false)
const state = ref({})
const deployment = ref({ mode: '', agentOnline: false, revision: '' })
const refreshError = ref('')
const server = reactive({ path: DEFAULT_CODE_PATH, service: '' })
const selected = ref([])
const configs = reactive(Object.create(null))
const restoreConfigOnRefresh = ref(false)
let timer
let statusRequest
const labels = {
  drain: '等待任务结束', server_check: '检查 Server 仓库', prepare: '检查 Worker 仓库',
  workers: '更新并重启 Worker', server_restart: '更新并重启 Server', verify: '核验运行版本',
  complete: '更新完成，已恢复领单', blocked: '更新暂停，领单仍关闭', aborted: '维护已结束',
}
const busy = computed(() => Boolean(state.value.phase && !['complete', 'aborted'].includes(state.value.phase)))
const isDocker = computed(() => deployment.value.mode === 'docker')
const isWindows = computed(() => deployment.value.mode === 'windows')
// 代理执行 Git 或 Docker 时暂停轮询，用阶段提示替代普通的离线状态。
const hostUpdateRunning = computed(() => isDocker.value && ['server_check', 'server_restart'].includes(state.value.phase))
// 与发起更新接口的前置检查一致，避免用过期的状态发起维护。
const canStart = computed(() => !busy.value && !restoreConfigOnRefresh.value && !refreshError.value && (
  isWindows.value || isDocker.value && deployment.value.agentOnline && Boolean(deployment.value.revision)
))
const canAbort = computed(() => {
  // Docker 预检只检查并拉取仓库引用，宿主机尚未收到重建命令，可以结束维护。
  const stage = state.value.phase === 'blocked' ? state.value.resume_phase : state.value.phase
  return ['drain', 'prepare'].includes(stage) || (state.value.server_mode === 'docker' && stage === 'server_check')
})
const phaseTagType = computed(() => {
  const phase = state.value.phase
  if (phase === 'complete') return 'success'
  if (phase === 'blocked' || phase === 'aborted') return 'warning'
  if (state.value.error) return 'danger'
  return 'info'
})

function withDefaultPath(config = {}) {
  return {
    path: String(config.path || '').trim() || DEFAULT_CODE_PATH,
    service: String(config.service || '').trim(),
  }
}

function configFor(id) {
  return configs[id] ||= withDefaultPath()
}

/** 新勾选的 Worker 自动带上默认代码目录，已填过的不覆盖。 */
watch(selected, (ids) => {
  for (const id of ids) {
    const row = configFor(id)
    if (!String(row.path || '').trim()) row.path = DEFAULT_CODE_PATH
  }
})

async function refresh() {
  if (statusRequest || saving.value) return
  const request = managedUpdate('status')
  statusRequest = request
  try {
    const result = await request
    if (statusRequest !== request) return
    if (!result || typeof result !== 'object' || Array.isArray(result)) throw new Error('更新状态接口响应无效')
    // 只有状态接口提供部署健康信息。旧版 Windows 服务没有部署方式字段，仍可沿用原表单。
    deployment.value = {
      mode: result.deployment_mode ?? 'windows',
      agentOnline: result.docker_agent_online,
      revision: result.server_revision,
    }
    state.value = result
    refreshError.value = ''
    // 初次成功读到批次时恢复上次填写的配置，之后轮询保留当前编辑内容。
    if (restoreConfigOnRefresh.value) {
      restoreConfigOnRefresh.value = false
      if (isWindows.value) Object.assign(server, withDefaultPath(result.server || server))
      selected.value = Object.keys(result.workers || {})
      for (const id of selected.value) {
        Object.assign(configFor(id), withDefaultPath(result.workers[id]?.config || configs[id]))
      }
    }
  } catch {
    if (statusRequest === request) refreshError.value = '暂时无法读取更新进度，页面会自动重试。'
  } finally {
    if (statusRequest === request) statusRequest = null
  }
}

function open() {
  stopRefresh()
  restoreConfigOnRefresh.value = true
  visible.value = true
  void refresh()
  timer = setInterval(refresh, 3000)
}

function stopRefresh() {
  clearInterval(timer)
}

async function submit(action, body) {
  // 提交前发出的状态请求可能晚到，丢弃旧快照以保留最新的批次阶段。
  statusRequest = null
  saving.value = true
  try {
    state.value = await managedUpdate(action, body)
  } catch (error) {
    ElMessage.error(error.response?.data?.detail || '更新操作失败')
  } finally {
    saving.value = false
    if (visible.value) void refresh()
  }
}

async function confirmStopped(task) {
  try {
    await ElMessageBox.confirm(
      '请先在设备上确认旧任务进程确实已退出。核销会将这条任务标为失败，上架结果须核验后再重跑。',
      '确认旧任务已停止',
      { type: 'warning' },
    )
  } catch {
    return
  }
  await submit('confirm-stopped', { task_id: task.task_id, consumer: task.consumer, queue: task.queue })
}

async function start() {
  if (!canStart.value) return
  const mode = deployment.value.mode
  const workers = Object.fromEntries(selected.value.map((id) => [id, { ...configFor(id) }]))
  // Docker Server 的仓库与 Compose 参数由宿主机管理，接口约定此处传 null。
  const serverTarget = isWindows.value ? { ...server } : null
  const windowsTargets = Object.values(workers)
  if (serverTarget) windowsTargets.push(serverTarget)
  if (windowsTargets.some(({ path, service }) => !path || !service)) {
    ElMessage.warning('请填写所有选中机器的代码目录和重启计划任务')
    return
  }
  try {
    await ElMessageBox.confirm('将暂停全部新任务领取，正在运行的任务会先执行完毕。', '开始更新')
  } catch {
    return
  }
  if (!canStart.value || deployment.value.mode !== mode) {
    ElMessage.warning('更新条件已变化，请查看当前状态')
    return
  }
  await submit('start', { server: serverTarget, workers })
}

onUnmounted(stopRefresh)
</script>

<style scoped>
.update-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-height: min(62vh, 560px);
  overflow: auto;
  padding-right: 2px;
}

.update-form {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.field-tip {
  margin: 0;
}

.field-tip :deep(.el-alert__title) {
  font-size: 12px;
  line-height: 1.5;
  font-weight: 400;
}

.label-with-tip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.tip-icon {
  color: var(--el-text-color-secondary);
  cursor: help;
  vertical-align: middle;
}

.update-section {
  margin: 0;
  padding: 14px 16px 4px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  background: var(--el-fill-color-blank);
}

.section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px 12px;
  margin-bottom: 12px;
}

.section-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.section-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.worker-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 8px;
}

.worker-row {
  padding: 10px 12px 2px;
  border-radius: 6px;
  background: var(--el-fill-color-light);
}

.worker-id {
  margin-bottom: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-regular);
}

.empty-hint {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.progress-section {
  padding-bottom: 12px;
}

.progress-alert {
  margin-bottom: 10px;
}

.target-code {
  margin-left: auto;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.status-block + .status-block {
  margin-top: 12px;
}

.status-label {
  margin-bottom: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-secondary);
}

.status-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.status-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 12px;
  padding: 8px 0;
  border-top: 1px solid var(--el-border-color-extra-light);
  font-size: 13px;
}

.status-item:first-child {
  border-top: none;
  padding-top: 0;
}

.status-main {
  color: var(--el-text-color-regular);
}

.status-error {
  width: 100%;
  font-size: 12px;
  color: var(--el-color-danger);
}

.dialog-footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}

:deep(.el-form-item) {
  margin-bottom: 12px;
}

:deep(.el-form-item__label) {
  margin-bottom: 4px !important;
  line-height: 1.3;
  color: var(--el-text-color-regular);
}
</style>
