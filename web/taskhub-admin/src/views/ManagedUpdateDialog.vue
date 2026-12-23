<!-- 设备页的托管更新弹窗。Server 单独维护，每台 Worker 用自己的批次号跟踪重启和操作。 -->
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
          v-if="!serverActive && !deployment.revision"
          type="warning"
          :closable="false"
          show-icon
          class="progress-alert"
          title="请先部署带 Git 版本标识的 Server 镜像。"
        />
      </section>
      <p v-if="restoreConfigOnRefresh && !refreshError" class="empty-hint">正在读取 Server 更新配置…</p>

      <!-- 独立更新期间仍允许选择其他设备。只有旧版整体维护批次需要锁住整张表单。 -->
      <el-form v-if="!exclusive && !restoreConfigOnRefresh"
        label-position="top" class="update-form" :disabled="saving" @submit.prevent>
        <el-form-item label="更新对象">
          <el-radio-group v-model="scope">
            <el-radio value="worker">更新 Worker</el-radio>
            <el-radio value="server" :disabled="serverActive || deployment.mode === 'disabled'">更新 Server</el-radio>
          </el-radio-group>
        </el-form-item>
        <section v-if="scope === 'server' && isWindows" class="update-section">
          <header class="section-head">
            <span class="section-title">Server</span>
            <span class="section-hint">网关本机代码目录</span>
          </header>
          <el-row :gutter="16">
            <el-col :xs="24" :sm="12">
              <el-form-item label="代码目录">
                <el-input v-model.trim="server.path" :placeholder="DEFAULT_CODE_PATH" clearable />
              </el-form-item>
            </el-col>
          </el-row>
        </section>

        <section v-if="scope === 'worker'" class="update-section">
          <header class="section-head">
            <span class="section-title">Worker</span>
            <span class="section-hint">填写所选设备的代码目录</span>
          </header>
          <el-form-item label="选择 Worker">
            <el-button :disabled="!selectableIds.length" @click="selected = [...selectableIds]">全选</el-button>
            <el-button v-if="selected.length" @click="selected = []">清空</el-button>
            <el-select
              v-model="selected"
              multiple
              filterable
              collapse-tags
              collapse-tags-tooltip
              placeholder="选择待更新设备"
              style="width: 100%"
            >
              <el-option
                v-for="device in enabledDevices"
                :key="device.device_id"
                :label="(device.display_name || device.device_id) + (workerBusy(device.device_id) ? '（更新中）' : '')"
                :value="device.device_id"
                :disabled="workerBusy(device.device_id)"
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
              </el-row>
            </div>
          </div>
          <p v-if="selected.length" class="empty-hint">已选 {{ selected.length }} 台，空闲设备可同时更新。</p>
        </section>
      </el-form>

      <section v-if="!restoreConfigOnRefresh && (isWindows || isDocker)" class="update-section">
        <header class="section-head">
          <span class="section-title">Server 更新</span>
          <el-button type="primary" :disabled="!canStartServer" :loading="saving"
            @click="start('server')">立即更新 Server</el-button>
        </header>
        <el-form label-position="top" @submit.prevent="saveSchedule">
          <el-form-item label="定时更新">
            <el-switch v-model="schedule.enabled" />
          </el-form-item>
          <el-form-item label="北京时间">
            <el-time-picker v-model="schedule.time" format="HH:mm" value-format="HH:mm" :clearable="false" />
          </el-form-item>
          <el-form-item v-if="isWindows && schedule.enabled" label="Server 代码目录">
            <el-input v-model.trim="schedule.path" />
          </el-form-item>
          <el-button native-type="submit" :loading="saving">保存定时设置</el-button>
          <span v-if="state.schedule?.last_started" class="section-hint">
            最近触发 {{ state.schedule.last_started }}
          </span>
        </el-form>
        <p class="empty-hint">更新时暂停全部领单，等待在跑任务结束。定时更新到点后最多补跑 30 分钟。</p>
        <p v-if="state.schedule_hint" class="section-hint">{{ state.schedule_hint }}</p>
      </section>

      <section v-if="!restoreConfigOnRefresh && (showPhase || hasWorkers)" class="update-section progress-section">
        <header v-if="showPhase" class="section-head">
          <span class="section-title">{{ state.scope === 'server' ? 'Server 更新' : '更新进度' }}</span>
          <el-tag size="small" :type="phaseTagType">{{ progressLabel }}</el-tag>
          <code v-if="state.target" class="target-code">{{ state.target.slice(0, 12) }}</code>
        </header>

        <el-alert
          v-if="showPhase && state.error"
          :title="state.error"
          type="error"
          :closable="false"
          show-icon
          class="progress-alert"
        />
        <p v-if="state.server_mode === 'docker' && state.phase === 'server_restart'" class="empty-hint">
          构建镜像和重建服务可能需要几分钟，连接恢复后本页会自动读取进度。
        </p>

        <div v-if="waitingTasks.length" class="status-block">
          <div class="status-label">等待结束的任务</div>
          <ul class="status-list">
            <li v-for="task in waitingTasks" :key="task.queue + ':' + task.task_id" class="status-item">
              <span class="status-main">
                {{ task.consumer || '未知设备' }} · {{ task.task_id }}
              </span>
              <el-button
                v-if="task.lease_expired && (state.phase === 'drain' || state.phase === 'blocked' && state.resume_phase === 'drain')"
                link
                type="warning"
                :disabled="saving || !!refreshError"
                @click="confirmStopped(task)"
              >
                确认已停止
              </el-button>
            </li>
          </ul>
        </div>

        <div v-if="hasWorkers" class="status-block">
          <div class="status-label">Worker 状态</div>
          <p v-if="independent" class="empty-hint">各台设备独立更新，版本仅供查看。已下发安装或重启指令的设备需等待回报或超时。</p>
          <ul class="status-list">
            <li v-for="(worker, id) in state.workers" :key="id" class="status-item">
              <span class="status-main">
                <strong>{{ id }}</strong>
                · {{ independent && worker.status === '已检查' && worker.apply_sent ? '安装中' : worker.status }}
                · {{ worker.online ? '在线' : '离线' }}
                <code v-if="worker.target" :title="worker.target"> · 目标 {{ worker.target.slice(0, 12) }}</code>
                <code v-if="worker.reported_version" :title="worker.reported_version"> · 运行 {{ worker.reported_version.slice(0, 12) }}</code>
              </span>
              <span v-if="canActOnWorker(worker)" class="worker-actions">
                <el-button v-if="worker.status === '失败'" size="small" type="primary" plain
                  :disabled="saving || !!refreshError" @click="workerAction(id, worker, 'retry')">重试</el-button>
                <el-button size="small" :disabled="saving || !!refreshError" @click="workerAction(id, worker, 'cancel')">
                  {{ worker.status === '失败' ? '结束更新' : '取消更新' }}
                </el-button>
              </span>
              <span v-if="worker.error" class="status-error">{{ worker.error }}</span>
              <span v-if="independent && worker.status === '失败' && worker.apply_sent !== false" class="status-error">
                该设备仍暂停领单，请重试或结束更新。
              </span>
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
        <el-button v-if="canAbort" :disabled="saving || !!refreshError" @click="submit('abort', { batch: state.batch })">结束维护</el-button>
        <el-button v-if="showPhase && state.phase === 'blocked'" :loading="saving" :disabled="!!refreshError" @click="submit('retry', { batch: state.batch })">
          {{ state.scope === 'server' ? '重试 Server' : '重试' }}
        </el-button>
        <el-button v-if="scope === 'worker' && !exclusive && !restoreConfigOnRefresh" type="primary" :loading="saving" :disabled="!canStart" @click="start('worker')">
          更新 Worker
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
// Vue 的响应式状态驱动部署方式与进度展示，卸载钩子负责停止轮询。
import { computed, onUnmounted, reactive, ref, watch } from 'vue'
// Element Plus 提供配置提示图标、提交错误消息和维护操作确认框。
import { ElMessage, ElMessageBox } from 'element-plus'
// 管理端 API 封装已有的登录认证和托管更新请求。
import { managedUpdate } from '../api'

const props = defineProps({ devices: { type: Array, required: true } })

/** 部署机统一仓库路径；输入框可清空，空路径提交前仍会校验。 */
const DEFAULT_CODE_PATH = String.raw`D:\waai_automation`

/** 服务端状态与表单草稿分开保存，轮询不覆盖管理员尚未提交的路径。 */
const visible = ref(false)
const saving = ref(false)
const state = ref({})
const deployment = ref({ mode: '', agentOnline: false, revision: '' })
const refreshError = ref('')
const server = reactive({ path: DEFAULT_CODE_PATH, service: '' })
const schedule = reactive({ enabled: false, time: '03:00', path: DEFAULT_CODE_PATH })
const selected = ref([])
const enabledDevices = computed(() => props.devices.filter((device) => device.enabled))
const scope = ref('worker')
const configs = reactive(Object.create(null))
const restoreConfigOnRefresh = ref(false)
let timer
let statusRequest
const labels = {
  drain: '等待任务结束', server_check: '检查 Server 仓库', prepare: '检查 Worker 仓库',
  workers: '更新并重启 Worker', server_restart: '更新并重启 Server', verify: '确认重启结果',
  complete: '更新完成，已恢复领单', blocked: '更新暂停，领单仍关闭', aborted: '维护已结束',
}
// 旧网关缺少独立维护标识，混合批次仍由原有整批按钮处理。新网关的 Worker 汇总阶段
// 只描述设备列表，不能拿它锁定 Server 或其他 Worker 的更新入口。
const phaseActive = computed(() => Boolean(state.value.phase && !['complete', 'aborted'].includes(state.value.phase)))
const independent = computed(() => typeof state.value.server_active === 'boolean' && ['worker', 'server'].includes(state.value.scope))
const exclusive = computed(() => !independent.value && phaseActive.value)
const serverActive = computed(() => independent.value ? state.value.server_active : phaseActive.value)
const showPhase = computed(() => !restoreConfigOnRefresh.value && Boolean(state.value.phase)
  && (!independent.value || state.value.scope === 'server'))
const hasWorkers = computed(() => Object.keys(state.value.workers || {}).length > 0)
function workerBusy(id) {
  return independent.value && ['等待', '检查中', '已检查', '重启中'].includes(state.value.workers?.[id]?.status)
}
const selectableIds = computed(() => enabledDevices.value.map(device => device.device_id)
  .filter(id => !workerBusy(id)))
const waitingTasks = computed(() => (state.value.running_tasks || []).filter(task =>
  serverActive.value || workerBusy(task.consumer)))
function canActOnWorker(worker) {
  return independent.value && worker.batch && ['等待', '检查中', '失败'].includes(worker.status)
}
const progressLabel = computed(() => {
  const stage = state.value.phase
  // 兼容协调器保留的中间阶段，单独更新 Server 时这里不会向 Worker 发送安装命令。
  if (state.value.scope === 'server') {
    if (['prepare', 'workers'].includes(stage)) return '准备部署 Server'
    if (stage === 'complete') return 'Server 更新完成，已解除全局暂停'
  }
  if (state.value.scope === 'worker' && stage === 'blocked') return 'Worker 更新暂停'
  if (state.value.scope === 'worker' && stage === 'complete') return 'Worker 已重启'
  return labels[stage] || stage
})
const isDocker = computed(() => deployment.value.mode === 'docker')
const isWindows = computed(() => deployment.value.mode === 'windows')
// 代理执行 Git 或 Docker 时暂停轮询，用阶段提示替代普通的离线状态。
const hostUpdateRunning = computed(() => isDocker.value && ['server_check', 'server_restart'].includes(state.value.phase))
// 与发起更新接口的前置检查一致，避免用过期的状态发起维护。
const ready = computed(() => !saving.value && !exclusive.value && !restoreConfigOnRefresh.value && !refreshError.value)
const canStartServer = computed(() => ready.value && !serverActive.value
  && (isWindows.value || isDocker.value && deployment.value.agentOnline && Boolean(deployment.value.revision)))
const canStart = computed(() => ready.value && selected.value.length > 0
  && selected.value.every(id => selectableIds.value.includes(id)))
const canAbort = computed(() => {
  if (!showPhase.value || !phaseActive.value) return false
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

async function refresh(afterSubmit = false) {
  if (statusRequest || (saving.value && !afterSubmit)) return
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
    if (serverActive.value || deployment.value.mode === 'disabled') scope.value = 'worker'
    // 初次成功读到批次时恢复上次填写的配置，之后轮询保留当前编辑内容。
    if (restoreConfigOnRefresh.value) {
      restoreConfigOnRefresh.value = false
      Object.assign(schedule, {
        enabled: Boolean(result.schedule?.enabled),
        time: result.schedule?.time || '03:00',
        path: result.schedule?.server?.path || DEFAULT_CODE_PATH,
      })
      if (isWindows.value) Object.assign(server, withDefaultPath(result.server || server))
      // 历史列表可能包含全部设备。只恢复目录，禁止重新打开时把历史任务全部勾选。
      selected.value = []
      for (const [id, worker] of Object.entries(result.workers || {})) {
        Object.assign(configFor(id), withDefaultPath(worker.config || configs[id]))
      }
    }
    // 管理员可在不同浏览器同时操作，另一窗口已启动的设备从当前草稿中移除。
    if (selected.value.some(id => !selectableIds.value.includes(id))) {
      selected.value = selected.value.filter(id => selectableIds.value.includes(id))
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
  statusRequest = null
}

async function submit(action, body) {
  if (saving.value) return
  // 提交前发出的状态请求可能晚到，丢弃旧快照以保留最新的批次阶段。
  statusRequest = null
  saving.value = true
  try {
    await managedUpdate(action, body)
    if (action === 'schedule') ElMessage.success('Server 定时设置已保存')
    if (action === 'start' && body.scope === 'worker') selected.value = []
  } catch (error) {
    const detail = error.response?.data?.detail
    ElMessage.error(typeof detail === 'string' ? detail : '更新操作失败，请检查配置和网络连接')
  } finally {
    // 写接口可能只返回当前批次，重新读取包含所有设备及 Server 健康信息的完整快照。
    if (visible.value) await refresh(true)
    saving.value = false
  }
}

async function workerAction(device, worker, action) {
  if (saving.value || refreshError.value || !canActOnWorker(worker)) return
  const { batch, status } = worker
  // 安装发出后，即使网关超时，远端命令仍可能在执行。明确告知管理员结束跟踪的实际效果。
  if (action === 'cancel' && (worker.apply_sent || (status === '失败' && worker.apply_sent !== false))) {
    try {
      await ElMessageBox.confirm(
        '结束跟踪将解除这台设备的更新暂停，不会回滚代码，也无法撤回已下发的指令。请先确认设备可以安全领单。',
        '结束 ' + device + ' 的更新', { type: 'warning', confirmButtonText: '结束更新' },
      )
    } catch {
      return
    }
  }
  // 确认期间可能有人重试了同一设备。带上原批次号，避免把操作意外应用到下一次更新。
  const current = state.value.workers?.[device]
  if (refreshError.value || current?.batch !== batch || current.status !== status || !canActOnWorker(current)) {
    ElMessage.warning('设备更新状态已变化，请重新查看')
    return
  }
  await submit('worker-action', { device, batch, action })
}

async function saveSchedule() {
  if (isWindows.value && schedule.enabled && !schedule.path) {
    ElMessage.warning('请填写 Server 代码目录')
    return
  }
  await submit('schedule', {
    enabled: schedule.enabled,
    time: schedule.time,
    server: isWindows.value && schedule.path ? { path: schedule.path } : null,
  })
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

async function start(updateScope) {
  // 立即更新独立于 Worker 勾选和定时开关，确认后只提交 Server 或 Worker 其中一项。
  const allowed = updateScope === 'server' ? canStartServer : canStart
  if (!allowed.value) return
  if (updateScope === 'server' && isWindows.value && scope.value !== 'server') {
    scope.value = 'server'
    ElMessage.info('请核对 Server 代码目录，再点击立即更新')
    return
  }
  const mode = deployment.value.mode
  const initialScope = scope.value
  const workers = updateScope === 'worker'
    ? Object.fromEntries(selected.value.map((id) => [id, { ...configFor(id) }])) : {}
  // Docker Server 的仓库与 Compose 参数由宿主机管理，接口约定此处传 null。
  const serverTarget = updateScope === 'server' && isWindows.value ? { ...server } : null
  const windowsTargets = Object.values(workers)
  if (serverTarget) windowsTargets.push(serverTarget)
  if (windowsTargets.some(({ path }) => !path)) {
    ElMessage.warning('请填写选中设备的代码目录')
    return
  }
  try {
    await ElMessageBox.confirm(updateScope === 'server'
      ? '将暂停全部新任务领取，正在运行的任务会先执行完毕。'
      : '所选 Worker 各自完成手头任务后更新，可同时进行。', updateScope === 'server' ? '立即更新 Server' : '开始更新')
  } catch {
    return
  }
  if (!allowed.value || deployment.value.mode !== mode || scope.value !== initialScope
    || (updateScope === 'worker' && (Object.keys(workers).length !== selected.value.length
      || selected.value.some(id => !Object.hasOwn(workers, id))))) {
    ElMessage.warning('更新条件已变化，请查看当前状态')
    return
  }
  await submit('start', { scope: updateScope, server: serverTarget, workers })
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
  overflow-wrap: anywhere;
}

.worker-actions {
  margin-left: auto;
}

.status-error {
  width: 100%;
  font-size: 12px;
  color: var(--el-color-danger);
  overflow-wrap: anywhere;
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
