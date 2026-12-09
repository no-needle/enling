<template>
  <div>
    <el-form :inline="true" class="toolbar">
      <el-form-item label="关键词">
        <el-input
          v-model="filter.q"
          clearable
          placeholder="task_id / job / 设备 / error"
          style="width: 200px"
          @keyup.enter="load"
        />
      </el-form-item>
      <el-form-item label="应用">
        <el-select v-model="filter.job" clearable filterable placeholder="全部" style="width: 160px">
          <el-option
            v-for="a in allApps"
            :key="a.job_name"
            :label="a.display_name || a.job_name"
            :value="a.job_name"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="device_id">
        <el-input v-model="filter.device_id" clearable placeholder="全部" style="width: 120px" />
      </el-form-item>
      <el-form-item label="状态">
        <el-select v-model="filter.status" clearable placeholder="全部" style="width: 120px">
          <el-option v-for="s in statuses" :key="s" :label="s" :value="s" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" @click="load">查询</el-button>
        <el-button @click="resetFilters">清空筛选</el-button>
        <el-button type="success" @click="openCreate">创建任务</el-button>
      </el-form-item>
    </el-form>

    <div class="batch-bar">
      <span class="ws-status" :class="wsOk ? 'on' : 'off'">
        {{ wsOk ? '实时连接' : '实时断开' }}
      </span>
      <span>已选 {{ selected.length }} 条</span>
      <el-button
        size="small"
        type="primary"
        :disabled="!selected.length"
        @click="batch('run_now')"
      >
        批量立即执行
      </el-button>
      <el-button size="small" :disabled="!selected.length" @click="batch('pause')">批量暂停</el-button>
      <el-button size="small" type="warning" :disabled="!selected.length" @click="batch('resume')">
        批量重启
      </el-button>
      <el-button size="small" :disabled="!selected.length" @click="batch('cancel')">批量取消</el-button>
      <el-button size="small" type="danger" :disabled="!selected.length" @click="batch('delete')">
        批量删除
      </el-button>
    </div>

    <el-alert v-if="listError" :title="listError" type="error" :closable="false" />
    <el-table
      :data="rows"
      v-loading="loading"
      :empty-text="Object.values(appliedFilter).some(Boolean) ? '没有符合当前筛选条件的任务' : '暂无任务'"
      border
      stripe
      @selection-change="onSel"
    >
      <el-table-column type="selection" width="42" />
      <el-table-column prop="task_id" label="task_id" min-width="150" />
      <el-table-column label="关联任务" min-width="125">
        <template #default="{ row }">
          <el-button v-if="row.payload?.upstream_task_id" link type="primary" @click="findRelatedTask(row.payload.upstream_task_id)">查看上游</el-button>
          <el-button v-if="row.payload?.downstream_task_id" link type="primary" @click="findRelatedTask(row.payload.downstream_task_id)">查看下游</el-button>
        </template>
      </el-table-column>
      <el-table-column label="应用" width="140">
        <template #default="{ row }">
          <div>{{ appDisplayName(row.job) }}</div>
          <div v-if="appDisplayName(row.job) !== row.job" class="muted">{{ row.job }}</div>
        </template>
      </el-table-column>
      <el-table-column prop="priority" label="优先级" width="70" />
      <el-table-column label="过期" width="160">
        <template #default="{ row }">
          {{ formatExpires(row.expires_at) }}
        </template>
      </el-table-column>
      <el-table-column label="设备" width="110">
        <template #default="{ row }">
          {{ (row.device_ids || []).join('、') || row.device_id || '任意' }}
        </template>
      </el-table-column>
      <el-table-column label="计划" width="150">
        <template #default="{ row }">
          <div>{{ scheduleLabel(row) }}</div>
          <div v-if="row.next_run_at" class="muted">{{ formatDateTime(row.next_run_at) }}</div>
        </template>
      </el-table-column>
      <el-table-column prop="status" label="状态" width="90">
        <template #default="{ row }">
          <span class="task-status" :data-status="row.status">{{ row.status }}</span>
        </template>
      </el-table-column>
      <el-table-column label="最近一次执行" min-width="215">
        <template #default="{ row }">
          <template v-if="row.started_at != null">
            <div>开始 {{ formatRunTime(row.started_at) }}</div>
            <div class="muted">结束 {{ formatRunTime(row.finished_at) }}</div>
            <div class="muted">耗时 {{ formatRunDuration(row.duration_sec) }}</div>
          </template>
          <span v-else>—</span>
        </template>
      </el-table-column>
      <el-table-column label="参数" min-width="160">
        <template #default="{ row }">
          <button type="button" class="json-preview" aria-label="查看任务详情" @click.stop="viewPayload(row)">
            <code>{{ shortJson(row.payload) }}</code>
          </button>
        </template>
      </el-table-column>
      <el-table-column label="错误" min-width="155">
        <template #default="{ row }">
          <div v-if="row.error" class="task-error">
            <el-tooltip :content="row.error" placement="top">
              <span class="task-error-text">{{ row.error }}</span>
            </el-tooltip>
            <el-button link type="primary" size="small" @click.stop="copyText(row.error, '已复制错误信息')">复制</el-button>
          </div>
          <span v-else>—</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="115" fixed="right">
        <template #default="{ row }">
          <el-dropdown trigger="hover" placement="bottom-start" :show-timeout="100" :hide-timeout="180"
            :persistent="false" popper-class="dispatch-actions-popper">
            <span class="dispatch-action-trigger" aria-label="任务操作">
              <el-button
                size="small"
                type="primary"
                :disabled="['执行中', '取消中'].includes(row.status) || (row.status === '成功' && (row.job === 'feishu_prepare_product' || row.job === 'doudian_prepare_feishu' || row.payload?.downstream_task_id))"
                @click.stop="onRunNow(row)"
              >立即执行</el-button>
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item @click="openTaskRuns(row)">执行记录</el-dropdown-item>
                <el-dropdown-item :disabled="!['计划中', '排队中'].includes(row.status)" @click="onPause(row)">暂停</el-dropdown-item>
                <el-dropdown-item :disabled="row.status === '取消中'" @click="onRequeue(row)">重启</el-dropdown-item>
                <el-dropdown-item :disabled="['成功', '失败', '取消中'].includes(row.status)" @click="onCancel(row)">取消</el-dropdown-item>
                <el-dropdown-item divided class="dispatch-action-delete" :disabled="row.status === '取消中'" @click="onDelete(row)">删除</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
      </el-table-column>
    </el-table>
    <div class="task-pagination">
      <el-button :disabled="loading || page === 1" @click="loadPage(page - 1)">上一页</el-button>
      <span>第 {{ page }} 页</span>
      <el-button :disabled="loading || !hasMore" @click="loadPage(page + 1)">下一页</el-button>
    </div>

    <el-dialog v-model="showPayload" title="任务参数 JSON" width="min(760px, 92vw)" destroy-on-close>
      <el-input
        v-if="editingPayload"
        v-model="payloadDraft"
        type="textarea"
        :rows="17"
        :disabled="savingPayload"
        aria-label="编辑任务参数 JSON"
      />
      <div v-else v-loading="detailLoading">
        <div class="json-content" tabindex="0">
          <JsonNode :key="jsonViewVersion" :value="jsonTree" :expanded="jsonExpanded" />
        </div>
      </div>
      <template #footer>
        <template v-if="editingPayload">
          <el-button :disabled="savingPayload" @click="editingPayload = false">取消编辑</el-button>
          <el-button type="primary" :loading="savingPayload" @click="savePayload">保存参数</el-button>
        </template>
        <template v-else>
          <el-button v-if="canEditPayload" :disabled="detailLoading" @click="editPayload">编辑参数</el-button>
          <el-button :disabled="detailLoading" @click="setJsonExpanded(true)">全部展开</el-button>
          <el-button :disabled="detailLoading" @click="setJsonExpanded(false)">全部收起</el-button>
          <el-button type="primary" :disabled="detailLoading" @click="copyPayload">复制 JSON</el-button>
        </template>
      </template>
    </el-dialog>

    <el-dialog v-model="showTaskRuns" :title="`执行记录 · ${runsTaskId}`" width="min(980px, 94vw)" destroy-on-close>
      <el-table v-loading="loadingTaskRuns" :data="taskRuns" row-key="id" empty-text="暂无执行记录">
        <el-table-column prop="id" label="执行批次 ID" min-width="160" show-overflow-tooltip />
        <el-table-column label="开始时间" min-width="155">
          <template #default="{ row }">{{ formatRunTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column label="结束时间" min-width="155">
          <template #default="{ row }">{{ formatRunTime(row.finished_at) }}</template>
        </el-table-column>
        <el-table-column label="耗时" min-width="110">
          <template #default="{ row }">{{ formatRunDuration(row.duration_sec) }}</template>
        </el-table-column>
        <el-table-column prop="device_id" label="执行设备" min-width="90" />
        <el-table-column prop="status" label="结果" min-width="90" />
        <el-table-column v-if="canReadTaskLogs" label="操作" width="102">
          <template #default="{ row }">
            <el-button link type="primary" @click="openTaskLog(row)">查看日志</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="taskRunTotal > taskRunPageSize" v-model:current-page="taskRunPage"
        :page-size="taskRunPageSize" :total="taskRunTotal" layout="prev, pager, next"
        @current-change="readTaskRuns()" />
      <template #footer>
        <el-button v-if="canReadTaskLogs && !taskRunTotal && !loadingTaskRuns" @click="openTaskLog(null)">查看旧日志</el-button>
        <el-button :loading="loadingTaskRuns" @click="readTaskRuns()">刷新记录</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="showTaskLog" :title="`运行日志 · ${taskLogRunId || logTaskId}`" width="min(960px, 94vw)" destroy-on-close>
      <div v-loading="loadingTaskLog">
        <el-button v-if="taskLogHasOlder" text @click="readTaskLog({ older: true })">加载更早日志</el-button>
        <pre class="json-content" tabindex="0">{{ taskLogContent || (loadingTaskLog ? '正在读取…' : taskLogEmpty) }}</pre>
      </div>
      <template #footer>
        <el-button :loading="loadingTaskLog" @click="readTaskLog()">刷新日志</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="showCreate" title="创建任务" width="640px" destroy-on-close>
      <el-form label-width="120px">
        <el-form-item label="应用" required>
          <el-select
            v-model="form.job"
            filterable
            placeholder="请先在「应用」中添加，再在此选择"
            style="width: 100%"
            @change="onAppChange"
          >
            <el-option
              v-for="a in apps"
              :key="a.job_name"
              :label="`${a.display_name || a.job_name} (${a.job_name})`"
              :value="a.job_name"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="!form.downstream_job" label="env_packages">
          <el-input v-model="form.env_packages_text" placeholder="选应用后自动填充，可改" />
        </el-form-item>
        <el-form-item :label="form.downstream_job ? '下游店铺' : '店铺'">
          <el-select
            v-model="form.shop_key"
            clearable
            filterable
            placeholder="可选；写入销售店铺等到参数"
            style="width: 100%"
            @change="onShopChange"
          >
            <el-option
              v-for="s in shops"
              :key="s.shop_key"
              :label="`${s.name} (${s.channel || s.shop_key})`"
              :value="s.shop_key"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.shop_key" :label="form.downstream_job ? '下游账号' : '账号'">
          <el-select
            v-model="form.account_name"
            clearable
            filterable
            placeholder="可选"
            style="width: 100%"
          >
            <el-option
              v-for="a in shopAccounts"
              :key="a.account_name"
              :label="accountOptionLabel(a)"
              :value="a.account_name"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="优先级">
          <el-input-number v-model="form.priority" :min="0" :max="9999" />
          <span class="hint">数字越大越先执行</span>
        </el-form-item>
        <el-form-item label="指定设备">
          <el-switch v-model="form.assign_device" />
        </el-form-item>
        <el-form-item v-if="form.assign_device" label="设备" required>
          <el-select
            v-model="form.device_ids"
            multiple
            clearable
            filterable
            allow-create
            default-first-option
            placeholder="选择或输入一台或多台设备"
            style="width: 100%"
          >
            <el-option
              v-for="d in devices"
              :key="d.device_id"
              :label="`${d.display_name || d.device_id} (${d.device_id})`"
              :value="d.device_id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="过期时间">
          <el-radio-group v-model="form.expire_mode">
            <el-radio-button value="never">永不过期</el-radio-button>
            <el-radio-button value="next_midnight">第二天 0 点</el-radio-button>
            <el-radio-button value="duration">自定义时长</el-radio-button>
            <el-radio-button value="absolute">指定时刻</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.expire_mode === 'duration'" label="时长" required>
          <el-input-number v-model="form.expire_amount" :min="1" :max="999999" />
          <el-select v-model="form.expire_unit" style="width: 100px; margin-left: 8px">
            <el-option label="分钟" value="minute" />
            <el-option label="小时" value="hour" />
            <el-option label="天" value="day" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.expire_mode === 'absolute'" label="到期时刻" required>
          <el-date-picker
            v-model="form.expires_at"
            type="datetime"
            placeholder="选择过期时间"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item :label="form.schedule_type === 'cron' && (form.upstream_job || form.downstream_job)
          ? '上游定时计划' : form.downstream_job ? '下游定时计划' : '定时计划'" required>
          <el-radio-group v-model="form.schedule_type">
            <el-radio-button value="immediate">立即</el-radio-button>
            <el-radio-button value="once_at">定点一次</el-radio-button>
            <el-radio-button value="cron">Cron</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.schedule_type === 'once_at'" label="执行时间" required>
          <el-date-picker
            v-model="form.once_at"
            type="datetime"
            placeholder="选择时间"
            style="width: 100%"
          />
        </el-form-item>
        <template v-if="form.schedule_type === 'cron'">
          <el-form-item label="重复规则" required>
            <el-select v-model="form.cron_mode">
              <el-option label="每隔几分钟" value="interval" />
              <el-option label="每天定时" value="daily" />
              <el-option label="每周定时" value="weekly" />
              <el-option label="自定义表达式" value="custom" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="form.cron_mode === 'interval'" label="执行间隔" required>
            <el-select v-model="form.cron_interval">
              <el-option v-for="minutes in cronIntervals" :key="minutes"
                :label="`每 ${minutes} 分钟`" :value="minutes" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="form.cron_mode === 'weekly'" label="执行日期" required>
            <el-select v-model="form.cron_days" multiple placeholder="选择星期">
              <el-option v-for="day in cronWeekdays" :key="day.value"
                :label="day.label" :value="day.value" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="['daily', 'weekly'].includes(form.cron_mode)" label="北京时间" required>
            <el-time-picker v-model="form.cron_time" format="HH:mm" value-format="HH:mm"
              placeholder="选择执行时间" />
          </el-form-item>
          <el-form-item v-if="form.cron_mode === 'custom'" label="Cron 表达式" required>
            <el-input v-model="form.cron_expr" placeholder="分 时 日 月 周（UTC）" />
          </el-form-item>
          <el-form-item v-else-if="cronExpression" label="Cron（UTC）">
            <code>{{ cronExpression }}</code>
          </el-form-item>
        </template>
        <el-form-item v-if="!form.downstream_job" label="上游应用">
          <el-select v-model="form.upstream_job" clearable filterable placeholder="可选，成功后创建当前任务"
            @change="form.upstream_result_key = (form.upstream_job === 'feishu_prepare_product') ? 'task_param' : ''">
            <el-option
              v-if="['doudian_publish', 'pdd_publish', 'tmall_publish'].includes(form.job)"
              label="飞书上架数据准备"
              value="feishu_prepare_product"
            />
            <el-option v-for="app in apps.filter((item) => item.job_name !== 'doudian_prepare_feishu' && item.job_name !== 'feishu_prepare_product')" :key="app.job_name"
              :label="app.display_name || app.job_name" :value="app.job_name" />
          </el-select>
        </el-form-item>
        <template v-if="form.upstream_job && form.upstream_job !== 'feishu_prepare_product'">
          <el-form-item label="上游运行设备">
            <el-select v-model="form.upstream_device_ids" multiple filterable clearable placeholder="可选，留空由可用 Worker 领取">
              <el-option v-for="device in devices" :key="device.device_id"
                :label="device.display_name || device.device_id" :value="device.device_id" />
            </el-select>
          </el-form-item>
          <el-form-item label="上游参数 JSON">
            <el-input v-model="form.upstream_payload_text" type="textarea" :rows="3" placeholder="留空使用上游应用默认参数" />
          </el-form-item>
          <el-form-item label="输出字段">
            <el-input v-model="form.upstream_result_key" placeholder="留空使用整个上游结果" />
          </el-form-item>
          <el-form-item label="写入下游字段">
            <el-input v-model="form.upstream_target_key" placeholder="task_param" />
            <div class="mapping-hint">上方填写从上游结果取哪个字段，这里填写写入下游参数 JSON 的键名（默认 task_param）。</div>
          </el-form-item>
        </template>
        <el-form-item v-if="!form.upstream_job" label="下游应用">
          <el-select v-model="form.downstream_job" clearable filterable placeholder="可选，当前任务成功后创建">
            <el-option v-for="app in apps" :key="app.job_name" :label="app.display_name || app.job_name" :value="app.job_name" />
          </el-select>
        </el-form-item>
        <template v-if="form.downstream_job">
          <el-form-item label="下游运行设备">
            <el-select v-model="form.downstream_device_ids" multiple filterable clearable placeholder="留空由可用 Worker 领取">
              <el-option v-for="device in devices" :key="device.device_id"
                :label="device.display_name || device.device_id" :value="device.device_id" />
            </el-select>
          </el-form-item>
          <el-form-item label="下游参数 JSON">
            <el-input v-model="form.downstream_payload_text" type="textarea" :rows="3" placeholder="留空使用下游应用默认参数" />
          </el-form-item>
          <el-form-item label="输出字段">
            <el-input v-model="form.upstream_result_key" :placeholder="form.job === 'feishu_prepare_product' ? 'task_param（默认）' : '留空使用整个上游结果'" />
          </el-form-item>
          <el-form-item label="写入下游字段">
            <el-input v-model="form.upstream_target_key" placeholder="task_param" />
            <div class="mapping-hint">上方填写从上游结果取哪个字段，这里填写写入下游参数 JSON 的键名（默认 task_param）。</div>
          </el-form-item>
        </template>
        <el-form-item label="任务参数 JSON" required>
          <el-input v-model="form.payload_text" type="textarea" :rows="10" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="onCreate">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { hasPerm, isLoggedIn } from '../auth'
import JsonNode from '../components/JsonNode.vue'
import { formatDateTime, formatUnixSeconds } from '../utils/datetime'
import {
  batchDispatch,
  cancelDispatch,
  connectTaskSocket,
  createDispatch,
  deleteDispatch,
  fetchDispatchLog,
  fetchDispatchRuns,
  listApps,
  listDevices,
  listDispatch,
  listShops,
  pauseDispatch,
  requeueDispatch,
  runNowDispatch,
  updateDispatchPayload,
} from '../api'

const statuses = ['计划中', '等待上游', '等待重试', '排队中', '已暂停', '执行中', '取消中', '成功', '已跳过', '失败']
const loading = ref(false)
const creating = ref(false)
const showCreate = ref(false)
const showPayload = ref(false)
const showTaskLog = ref(false)
const logTaskId = ref('')
const taskLogContent = ref('')
const loadingTaskLog = ref(false)
const showTaskRuns = ref(false)
const runsTaskId = ref('')
const taskRuns = ref([])
const taskRunTotal = ref(0)
const taskRunPage = ref(1)
const taskRunPageSize = 20
const loadingTaskRuns = ref(false)
let taskRunsRequest = 0
const taskLogRunId = ref(null)
const taskLogHasOlder = ref(false)
const taskLogEmpty = ref('')
let taskLogCursor = 0
let taskLogFirst = 0
let taskLogRequest = 0
let taskLogPending = false
let taskLogTimer
const canReadTaskLogs = computed(() => !isLoggedIn() || (hasPerm('dispatch:read') && hasPerm('log:read')))

function formatRunTime(value) {
  // started_at / finished_at 是 Unix 秒；统一按北京时间展示
  return formatUnixSeconds(value)
}

// 接口返回秒。短批次保留小数，较长批次按小时、分钟和秒展示。
function formatRunDuration(value) {
  if (value == null) return '—'
  if (value < 60) return `${value.toFixed(2)} 秒`
  const seconds = Math.floor(value)
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor(seconds / 60) % 60
  return `${hours ? `${hours} 小时 ` : ''}${minutes} 分 ${seconds % 60} 秒`
}

async function openTaskRuns(row) {
  runsTaskId.value = row.task_id
  taskRunPage.value = 1
  taskRuns.value = []
  taskRunTotal.value = 0
  showTaskRuns.value = true
  await readTaskRuns()
}

async function readTaskRuns() {
  const request = ++taskRunsRequest
  loadingTaskRuns.value = true
  try {
    const result = await fetchDispatchRuns(runsTaskId.value, {
      limit: taskRunPageSize,
      offset: (taskRunPage.value - 1) * taskRunPageSize,
    })
    if (request !== taskRunsRequest) return
    taskRuns.value = result.items
    taskRunTotal.value = result.total
  } catch (error) {
    if (request === taskRunsRequest) ElMessage.error(error?.response?.data?.detail || '读取执行记录失败')
  } finally {
    if (request === taskRunsRequest) loadingTaskRuns.value = false
  }
}

async function openTaskLog(run) {
  logTaskId.value = runsTaskId.value
  taskLogRunId.value = run?.id || null
  taskLogEmpty.value = run?.status === '执行中' ? '日志同步中…' : '暂无近 72 小时的执行日志'
  showTaskLog.value = true
  await switchTaskLogRun()
}

async function switchTaskLogRun() {
  taskLogContent.value = ''
  taskLogHasOlder.value = false
  taskLogCursor = 0
  taskLogFirst = 0
  await readTaskLog()
}

async function readTaskLog({ quiet = false, older = false } = {}) {
  if (!showTaskLog.value || (quiet && taskLogPending)) return
  const request = ++taskLogRequest
  taskLogPending = true
  if (!quiet) loadingTaskLog.value = true
  try {
    // 两个游标分别用于追加实时日志和向上翻历史，切换批次时重置。
    const data = await fetchDispatchLog(logTaskId.value, {
      run_id: taskLogRunId.value,
      after: older ? undefined : taskLogCursor,
      before: older ? taskLogFirst : undefined,
    })
    if (request !== taskLogRequest || !showTaskLog.value) return
    if (data.run_id) {
      taskLogRunId.value = data.run_id
      if (!taskLogCursor || older) {
        taskLogFirst = data.first || taskLogFirst
        taskLogHasOlder.value = !!data.truncated
      }
      if (!older) taskLogCursor = data.cursor
      const parts = older ? [data.content, taskLogContent.value] : [taskLogContent.value, data.content]
      taskLogContent.value = parts.filter(Boolean).join('\n')
    } else {
      taskLogRunId.value = null
      taskLogCursor = 0
      taskLogFirst = 0
      taskLogHasOlder.value = false
      taskLogContent.value = data.content || ''
    }
  } catch (error) {
    if (!quiet && request === taskLogRequest) ElMessage.error(error?.response?.data?.detail || '读取任务日志失败')
  } finally {
    if (request === taskLogRequest) {
      taskLogPending = false
      loadingTaskLog.value = false
    }
  }
}
const editingPayload = ref(false)
const savingPayload = ref(false)
const payloadDraft = ref('')
const jsonViewVersion = ref(0)
const jsonExpanded = ref(null)
const detailTask = ref(null)
const detailShops = ref([])
const detailLoading = ref(false)
let detailRequest = 0
const rows = ref([])
const listError = ref('')
const page = ref(1)
const hasMore = ref(false)
const pageSize = 50
let loadSequence = 0
let openedSocket = false
let activePage = true
let wasDeactivated = false
let listLoaded = false
const selected = ref([])
const apps = ref([])
const allApps = ref([])
const shops = ref([])
const devices = ref([])
const wsOk = ref(false)
let ws = null
let wsRetryTimer = null
const route = useRoute()
const filter = reactive({ q: '', job: '', device_id: '', status: '' })
const appliedFilter = reactive({ ...filter })
const form = reactive({
  job: '',
  env_packages_text: '',
  priority: 0,
  assign_device: false,
  upstream_job: '',
  downstream_job: '',
  downstream_device_ids: [],
  downstream_payload_text: '',
  upstream_device_ids: [],
  upstream_payload_text: '',
  upstream_result_key: '',
  upstream_target_key: 'task_param',
  device_ids: [],
  shop_key: '',
  account_name: '',
  expire_mode: 'never',
  expire_amount: 1,
  expire_unit: 'hour',
  expires_at: '',
  schedule_type: 'immediate',
  once_at: '',
  cron_mode: 'interval',
  cron_interval: 5,
  cron_time: '09:00',
  cron_days: [1],
  cron_expr: '*/5 * * * *',
  payload_text: '{\n  "mode": "once"\n}',
})

// 只提供能整除一小时的间隔，确保整点前后的实际执行间隔相同。
const cronIntervals = [1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60]
const cronWeekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
  .map((label, index) => ({ label, value: (index + 1) % 7 }))

const cronExpression = computed(() => {
  if (form.cron_mode === 'custom') return form.cron_expr.trim()
  if (form.cron_mode === 'interval') {
    const minutes = form.cron_interval
    return `${minutes === 60 ? '0' : `*/${minutes}`} * * * *`
  }
  if (!form.cron_time) return ''
  const [hour, minute] = form.cron_time.split(':').map(Number)
  // 调度服务用 UTC 匹配 Cron。北京时间早上八点前还需把每周执行日回拨一天。
  const utcHour = (hour + 16) % 24
  if (form.cron_mode === 'daily') return `${minute} ${utcHour} * * *`
  if (!form.cron_days.length) return ''
  const utcDays = form.cron_days
    .map((day) => (day + (hour < 8 ? 6 : 0)) % 7)
    .sort((a, b) => a - b)
  return `${minute} ${utcHour} * * ${utcDays.join(',')}`
})

const shopAccounts = computed(() => {
  const s = shops.value.find((x) => x.shop_key === form.shop_key)
  return (s?.accounts || []).filter((a) => a.enabled)
})

function formatExpires(value) {
  // expires_at 为 UTC ISO；空表示永不过期
  if (!value) return '永不过期'
  return formatDateTime(value, value)
}

function buildExpirePayload() {
  if (form.expire_mode === 'never') {
    return { expire_preset: 'never' }
  }
  if (form.expire_mode === 'next_midnight') {
    return { expire_preset: 'next_midnight' }
  }
  if (form.expire_mode === 'duration') {
    const n = Number(form.expire_amount) || 0
    if (n <= 0) throw new Error('请填写有效时长')
    const unit = form.expire_unit
    const sec = unit === 'day' ? n * 86400 : unit === 'hour' ? n * 3600 : n * 60
    return { expire_in_sec: sec }
  }
  if (!form.expires_at) throw new Error('请选择过期时刻')
  return { expires_at: form.expires_at.toISOString() }
}

function accountOptionLabel(account) {
  const phone = account.phone || account.login_id
  return phone && phone !== account.account_name
    ? `${account.account_name}（${phone}）`
    : account.account_name
}

const detailPayload = computed(() => detailTask.value?.payload ?? {})
const detailSource = computed(() => detailPayload.value.channel_task ?? {})
const detailShopName = computed(() =>
  detailPayload.value.shop || detailPayload.value['销售店铺'] || detailSource.value.shop ||
  detailPayload.value.task_params?.['销售店铺'] || detailPayload.value.task_params?.shop,
)
const detailChannel = computed(() =>
  detailSource.value.channel || detailPayload.value['销售渠道'] || detailPayload.value.task_params?.['销售渠道'],
)
const detailAccountName = computed(() =>
  detailTask.value?.account_name || detailPayload.value.account_name || detailPayload.value['子账号'],
)
const detailShop = computed(() => {
  const key = detailTask.value?.shop_key
  if (key) return detailShops.value.find((shop) => shop.shop_key === key)
  // 旧队列副本只有店名与渠道，只有唯一匹配时才展示账号，避免串店。
  if (!detailShopName.value) return undefined
  const matches = detailShops.value.filter((shop) =>
    shop.name === detailShopName.value && (!detailChannel.value || shop.channel === detailChannel.value),
  )
  return matches.length === 1 ? matches[0] : undefined
})
const detailAccounts = computed(() => singleTaskAccount(detailShop.value?.accounts, detailAccountName.value))

function singleTaskAccount(accounts = [], accountName) {
  const eligible = accounts.filter((account) =>
    accountName ? account.account_name === accountName : account.enabled,
  )
  return eligible.length === 1 ? eligible : []
}
function displayPayload(payload) {
  // 店铺、来源任务和账号信息可从嵌套字段查看，省去重复的顶层字段。
  const result = { ...payload }
  const channel = result['销售渠道']
  if (result.shop_info) {
    result.shop_info = {
      ...result.shop_info,
      accounts: singleTaskAccount(result.shop_info.accounts, result.account_name || result['子账号']),
    }
  }
  delete result.shop
  delete result.legacy_source_id
  delete result.account_name
  delete result['销售店铺']
  delete result['销售渠道']
  delete result['子账号']
  if (result.channel == null && channel != null) result.channel = channel
  if (!result.channel_task) return result

  // 旧数据用来源字段补齐外层，自定义业务参数完整保留在 task_param。
  const { channel_task: source, task_param: existingTaskParam, ...metadata } = result
  const { task_id: sourceTaskId, ...sourceFields } = source
  return {
    ...sourceFields,
    ...metadata,
    shop: payload.shop ?? sourceFields.shop,
    source_task_id: sourceTaskId || payload.legacy_source_id,
    task_param: existingTaskParam ?? sourceFields,
  }
}

const formattedPayload = computed(() => {
  const payload = detailPayload.value
  if (!payload.legacy_source_id || payload.shop_info) return JSON.stringify(displayPayload(payload), null, 2)
  // 历史副本没有店铺快照，详情按当前店铺管理的数据补齐 JSON。
  return JSON.stringify(displayPayload({
    ...payload,
    task_id: detailTask.value.task_id,
    shop_info: {
      shop_key: detailShop.value?.shop_key || null,
      name: detailShop.value?.name || detailShopName.value || null,
      channel: detailShop.value?.channel || detailChannel.value || null,
      platform: detailShop.value?.platform || null,
      accounts: detailAccounts.value.map(({ account_name, login_id, phone, enabled }) => ({
        account_name,
        login_id,
        phone: phone || login_id || '',
        enabled,
      })),
    },
  }), null, 2)
})

const jsonTree = computed(() => JSON.parse(formattedPayload.value))
const canEditPayload = computed(() =>
  ['排队中', '已暂停', '计划中', '失败'].includes(detailTask.value?.status),
)

function editPayload() {
  const { run_device_id, channel_task, ...business } = detailPayload.value
  // 渠道副本只编辑业务对象，调度字段和来源在服务端保留。
  const editable = channel_task
    ? { record_id: channel_task.record_id, ...business.task_param }
    : business
  payloadDraft.value = JSON.stringify(editable, null, 2)
  editingPayload.value = true
}

async function savePayload() {
  if (savingPayload.value) return
  let payload
  try {
    payload = JSON.parse(payloadDraft.value)
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) throw new Error()
  } catch {
    ElMessage.warning('请输入合法的 JSON 对象')
    return
  }
  savingPayload.value = true
  const task = detailTask.value
  const previousRow = rows.value.find((row) => row.task_id === task.task_id)
  try {
    const updated = await updateDispatchPayload(task.task_id, {
      payload,
      expected_updated_at: task.updated_at,
    })
    if (detailTask.value === task) {
      detailTask.value = updated
      editingPayload.value = false
    }
    ElMessage.success('任务参数已保存')
    applyTaskResponse(previousRow, updated)
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '保存参数失败')
  } finally {
    savingPayload.value = false
  }
}

function setJsonExpanded(expanded) {
  jsonExpanded.value = expanded
  // 重新挂载节点，将全局操作应用到用户之前手动展开或收起的节点。
  jsonViewVersion.value += 1
}

async function viewPayload(row) {
  setJsonExpanded(null)
  editingPayload.value = false
  detailTask.value = row
  detailShops.value = []
  showPayload.value = true
  const request = ++detailRequest
  detailLoading.value = Boolean(row.payload?.legacy_source_id && !row.payload?.shop_info)
  if (!detailLoading.value) return
  try {
    const items = await listShops()
    if (request === detailRequest) detailShops.value = items
  } catch (error) {
    if (request === detailRequest) {
      ElMessage.warning(error?.response?.status === 403 ? '当前账号无权查看店铺登录信息' : '读取店铺账号失败')
    }
  } finally {
    if (request === detailRequest) detailLoading.value = false
  }
}

function copyPayload() {
  return copyText(formattedPayload.value, '已复制任务参数 JSON')
}

async function copyText(value, successMessage) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value)
    } else {
      // 局域网 HTTP 页面可能没有 Clipboard API，用临时文本框复制完整内容。
      const active = document.activeElement
      const field = document.createElement('textarea')
      field.value = value
      field.readOnly = true
      field.style.cssText = 'position:fixed;opacity:0;pointer-events:none'
      const container = active?.closest('.el-dialog') || document.body
      container.appendChild(field)
      try {
        field.select()
        if (!document.execCommand('copy')) throw new Error('复制未获允许')
      } finally {
        field.remove()
        active?.focus()
      }
    }
    ElMessage.success(successMessage)
  } catch {
    ElMessage.error('复制失败，请检查浏览器剪贴板权限')
  }
}

function shortJson(obj) {
  try {
    const s = JSON.stringify(displayPayload(obj ?? {}))
    return s.length > 80 ? s.slice(0, 80) + '…' : s
  } catch {
    return ''
  }
}

function scheduleLabel(row) {
  const t = row.schedule_type || 'immediate'
  if (t === 'immediate') return '立即'
  if (t === 'once_at') return '定点一次'
  if (t === 'cron') return `cron ${row.schedule_expr || ''}`.trim()
  return t
}

/** 应用列：优先显示中文名，找不到则回退 job_name */
function appDisplayName(job) {
  const name = (job || '').trim()
  if (name === 'feishu_prepare_product' || name === 'doudian_prepare_feishu') {
    return '飞书上架参数准备'
  }
  if (!name) return '-'
  const a = allApps.value.find((x) => x.job_name === name)
  return (a && a.display_name) || name
}

function onSel(rowsSel) {
  selected.value = rowsSel
}

function onAppChange(jobName) {
  const prepJobs = ['doudian_publish', 'pdd_publish', 'tmall_publish']
  if (!prepJobs.includes(jobName) && form.upstream_job === 'feishu_prepare_product') {
    form.upstream_job = ''
  }
  const a = apps.value.find((x) => x.job_name === jobName)
  if (!a) return
  form.env_packages_text = (a.env_packages || []).join(', ')
  form.payload_text = JSON.stringify(a.default_payload || {}, null, 2)
}

function onShopChange() {
  form.account_name = ''
}

async function openCreate() {
  showCreate.value = true
  try {
    const [appItems, shopItems, deviceItems] = await Promise.all([
      listApps({ enabled_only: true }),
      listShops({ enabled_only: true }),
      listDevices({ enabled_only: true }),
    ])
    // 内置准备应用只在上游选择器出现，不能作为独立的执行应用创建。
    // 准备应用只作上游，不作为独立执行应用创建。
    apps.value = appItems.filter(
      (app) =>
        app.job_name !== 'doudian_prepare_feishu'
        && app.job_name !== 'feishu_prepare_product',
    )
    shops.value = shopItems
    devices.value = deviceItems
    if (!apps.value.length) {
      ElMessage.warning('暂无启用应用，请先到「应用」页添加')
      form.job = ''
      return
    }
    if (!form.job || !apps.value.some((a) => a.job_name === form.job)) {
      form.job = apps.value[0].job_name
      onAppChange(form.job)
    }
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  }
}

function load() {
  return loadPage(1, { ...filter })
}

function resetFilters() {
  Object.assign(filter, { q: '', job: '', device_id: '', status: '' })
  return load()
}

async function loadPage(targetPage, query = { ...appliedFilter }) {
  const sequence = ++loadSequence
  loading.value = true
  listError.value = ''
  try {
    const data = await listDispatch({
      q: query.q || undefined,
      job: query.job || undefined,
      device_id: query.device_id || undefined,
      status: query.status || undefined,
      limit: pageSize,
      offset: (targetPage - 1) * pageSize,
    })
    if (sequence !== loadSequence) return
    if (targetPage > 1 && !data.items?.length) {
      return await loadPage(1, query)
    }
    Object.assign(appliedFilter, query)
    page.value = targetPage
    rows.value = data.items || []
    hasMore.value = Boolean(data.has_more)
    listLoaded = true
  } catch (e) {
    if (sequence !== loadSequence) return
    const detail = e?.response?.data?.detail
    const status = e?.response?.status
    const reason = typeof detail === 'string' ? detail : e.message
    listError.value = [status ? `任务列表请求失败（HTTP ${status}）` : '任务列表请求失败', reason]
      .filter(Boolean).join(' · ')
  } finally {
    if (sequence === loadSequence) loading.value = false
  }
}

function findRelatedTask(taskId) {
  Object.assign(filter, { q: taskId, job: '', device_id: '', status: '' })
  void load()
}

async function onCreate() {
  let payload = {}
  try {
    payload = JSON.parse(form.payload_text || '{}')
  } catch {
    ElMessage.error('任务参数不是合法 JSON')
    return
  }
  if (!form.job?.trim()) {
    ElMessage.error('请选择应用')
    return
  }
  if (form.assign_device && !form.device_ids.length) {
    ElMessage.error('请至少指定一台运行设备')
    return
  }
  let schedule_expr = ''
  if (form.schedule_type === 'once_at') {
    if (!form.once_at) {
      ElMessage.error('请选择执行时间')
      return
    }
    schedule_expr = form.once_at.toISOString()
  } else if (form.schedule_type === 'cron') {
    schedule_expr = cronExpression.value
    if (schedule_expr.split(/\s+/).length !== 5) {
      ElMessage.error(form.cron_mode === 'custom'
        ? '请填写五段 Cron 表达式'
        : '请选择完整的重复执行时间')
      return
    }
  }

  const upstreamJob = form.upstream_job
  const downstreamJob = form.downstream_job
  if (upstreamJob === 'feishu_prepare_product') {
    // 与网关使用相同的三个来源，允许任务参数中的渠道引用或业务对象提供记录 ID。
    const recordIds = [payload?.record_id, payload?.task_param?.record_id, payload?.channel_task?.record_id]
    if (!recordIds.some((id) => typeof id === 'string' && id.trim())) {
      ElMessage.error('请选择飞书记录：任务参数需要有效的 record_id')
      return
    }
  }
  let downstreamPayload = payload
  let upstream
  if (upstreamJob && upstreamJob !== 'feishu_prepare_product') {
    try {
      const raw = form.upstream_payload_text.trim()
      const payload = raw ? JSON.parse(raw) : null
      if (raw && (!payload || typeof payload !== 'object' || Array.isArray(payload))) throw new Error()
      upstream = {
        job: upstreamJob, payload, device_ids: form.upstream_device_ids, result_key: form.upstream_result_key.trim(),
        target_key: form.upstream_target_key.trim() || 'task_param',
      }
    } catch {
      ElMessage.warning('上游参数必须是 JSON 对象')
      return
    }
  }
  if (downstreamJob) {
    try {
      const raw = form.downstream_payload_text.trim()
      downstreamPayload = raw ? JSON.parse(raw) : {}
      if (!downstreamPayload || typeof downstreamPayload !== 'object' || Array.isArray(downstreamPayload)) throw new Error()
    } catch {
      ElMessage.warning('下游参数必须是 JSON 对象')
      return
    }
    // 将当前应用作为上游提交，复用已有的单一依赖创建接口。
    upstream = {
      job: form.job.trim(), payload, device_ids: form.assign_device ? form.device_ids : [],
      result_key: form.upstream_result_key.trim() || (form.job === 'feishu_prepare_product' ? 'task_param' : ''),
      target_key: form.upstream_target_key.trim() || 'task_param',
    }
  }
  let expireFields
  try {
    expireFields = buildExpirePayload()
  } catch (e) {
    ElMessage.warning(e.message || '过期时间无效')
    return
  }
  creating.value = true
  try {
    await createDispatch({
      job: downstreamJob || form.job.trim(),
      payload: downstreamPayload,
      env_packages: downstreamJob ? [] : form.env_packages_text
        .split(/[,，\s]+/)
        .map((x) => x.trim())
        .filter(Boolean),
      assign_device: downstreamJob ? form.downstream_device_ids.length > 0 : !!form.assign_device,
      device_ids: downstreamJob ? form.downstream_device_ids : form.assign_device ? form.device_ids : [],
      shop_key: form.shop_key || '',
      account_name: form.account_name || '',
      priority: Number(form.priority) || 0,
      schedule_type: form.schedule_type,
      schedule_expr,
      ...expireFields,
      prepare_feishu: upstreamJob === 'feishu_prepare_product',
      upstream,
    })
    ElMessage.success('已创建')
    showCreate.value = false
    await load()
  } catch (e) {
    const detail = e?.response?.data?.detail
    ElMessage.error(
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail.map((x) => x.msg || x).join('; ')
          : e.message || '创建失败',
    )
  } finally {
    creating.value = false
  }
}

async function onPause(row) {
  try {
    applyTaskResponse(row, await pauseDispatch(row.task_id))
    ElMessage.success('已暂停')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '暂停失败')
  }
}

async function onCancel(row) {
  try {
    const task = await cancelDispatch(row.task_id)
    applyTaskResponse(row, task)
    ElMessage.success(task.status === '取消中' ? '已请求取消，等待设备停止' : '已取消')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '取消失败')
  }
}

async function onRunNow(row) {
  try {
    applyTaskResponse(row, await runNowDispatch(row.task_id))
    ElMessage.success('已立即入队，等待设备领取')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '立即执行失败')
  }
}

async function onRequeue(row) {
  try {
    applyTaskResponse(row, await requeueDispatch(row.task_id))
    ElMessage.success('已重启入队')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '重启失败')
  }
}

async function onDelete(row) {
  try {
    await ElMessageBox.confirm(`删除任务 ${row.task_id}？`, '确认', { type: 'warning' })
    await deleteDispatch(row.task_id)
    applyWsEvent({ type: 'task_deleted', task_id: row.task_id })
    ElMessage.success('已删除')
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '删除失败')
  }
}

async function batch(action) {
  const ids = selected.value.map((r) => r.task_id)
  const labels = {
    run_now: '立即执行',
    pause: '暂停',
    resume: '重启',
    cancel: '取消',
    delete: '删除',
  }
  try {
    await ElMessageBox.confirm(
      `对 ${ids.length} 条任务执行「${labels[action] || action}」？`,
      '批量操作',
      { type: action === 'delete' ? 'warning' : 'info' },
    )
    const res = await batchDispatch({ action, task_ids: ids })
    ElMessage.success(`完成：成功 ${res.ok_count}，失败 ${res.fail_count}`)
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '批量失败')
  }
}

function rowMatchesFilter(row) {
  const filter = appliedFilter
  if (filter.job && row.job !== filter.job) return false
  if (filter.device_id && row.device_id !== filter.device_id
    && !row.device_ids?.includes(filter.device_id)) return false
  if (filter.status && row.status !== filter.status) return false
  if (filter.q) {
    const q = filter.q.toLowerCase()
    const blob = `${row.task_id} ${row.job} ${row.device_id || ''} ${row.error || ''}`.toLowerCase()
    if (!blob.includes(q)) return false
  }
  return true
}

function applyTaskResponse(previousRow, task) {
  // 请求期间可能已收到实时推送。仅在原行仍在时合并响应，避免覆盖后续状态。
  if (previousRow && rows.value.find((row) => row.task_id === previousRow.task_id) === previousRow) {
    applyWsEvent({ type: 'task_updated', task })
  }
}

function applyWsEvent(msg) {
  if (!msg || !msg.type) return
  if (msg.type === 'hello') {
    wsOk.value = true
    return
  }
  if (msg.type === 'task_deleted') {
    const tid = msg.task_id || msg.task?.task_id
    if (!tid) return
    rows.value = rows.value.filter((r) => r.task_id !== tid)
    return
  }
  if (msg.type === 'task_updated' || msg.type === 'task_created') {
    const task = msg.task
    if (!task?.task_id) return
    const idx = rows.value.findIndex((r) => r.task_id === task.task_id)
    if (!rowMatchesFilter(task)) {
      if (idx >= 0) rows.value.splice(idx, 1)
      return
    }
    if (idx >= 0) {
      rows.value[idx] = { ...rows.value[idx], ...task }
    } else if (page.value === 1 && msg.type === 'task_created') {
      rows.value.unshift(task)
      if (rows.value.length > pageSize) {
        rows.value.pop()
        hasMore.value = true
      }
    }
  }
}

function startWs() {
  stopWs()
  try {
    ws = connectTaskSocket((msg) => applyWsEvent(msg))
    ws.onopen = () => {
      wsOk.value = true
      // 重连补查不能覆盖正在执行的显式查询或翻页。
      if (openedSocket && !loading.value) void loadPage(page.value)
      openedSocket = true
    }
    ws.onclose = () => {
      wsOk.value = false
      wsRetryTimer = setTimeout(startWs, 3000)
    }
    ws.onerror = () => {
      wsOk.value = false
    }
  } catch {
    wsOk.value = false
    wsRetryTimer = setTimeout(startWs, 5000)
  }
}

function stopWs() {
  if (wsRetryTimer) {
    clearTimeout(wsRetryTimer)
    wsRetryTimer = null
  }
  if (ws) {
    try {
      ws.onclose = null
      ws.close()
    } catch {
      /* ignore */
    }
    ws = null
  }
  wsOk.value = false
}

onMounted(() => {
  // 总览点状态跳转时带 ?status=，进入后按该状态查询。
  const status = String(route.query.status || '').trim()
  if (status) filter.status = status
  taskLogTimer = setInterval(() => {
    if (activePage) void readTaskLog({ quiet: true })
  }, 3000)
  // 应用列表用于筛选选项，任务查询无需等待应用列表请求结束。
  listApps().then((items) => { allApps.value = items }).catch(() => { allApps.value = [] })
  void load()
  startWs()
})

onActivated(() => {
  activePage = true
  // 空白首屏可能来自暂时不可用的网关。重新进入时只补查失败或无筛选的空列表。
  if (wasDeactivated && !loading.value
    && (!listLoaded || listError.value || (!rows.value.length && !Object.values(appliedFilter).some(Boolean)))) {
    if (listLoaded) void loadPage(page.value)
    else void load()
  }
  wasDeactivated = false
})

let lastRouteStatus = String(route.query.status || '').trim()
watch(
  () => route.name === 'dispatch' ? String(route.query.status || '').trim() : null,
  (status) => {
    // 离开缓存页时保留查询，回到普通入口时清除上一次总览带来的筛选。
    if (status === null) return
    const routeStatus = status || lastRouteStatus
    lastRouteStatus = status
    if (routeStatus && (status !== filter.status || status !== appliedFilter.status)) {
      filter.status = status
      void load()
    }
  },
)

onDeactivated(() => {
  activePage = false
  wasDeactivated = true
})

onUnmounted(() => {
  clearInterval(taskLogTimer)
  stopWs()
})
</script>

<style scoped>
.task-pagination {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  margin-top: 12px;
}
/* 只给背景加透明度，状态文字保持清晰。 */
.task-status {
  --status-background: rgb(100 116 139 / 16%);
  --status-color: #334155;
  display: inline-block;
  padding: 0 8px;
  border-radius: 4px;
  font-weight: 600;
  background-color: var(--status-background);
  color: var(--status-color);
}
.task-status[data-status="计划中"] {
  --status-background: rgb(99 102 241 / 16%);
  --status-color: #3730a3;
}
.task-status[data-status="等待上游"] {
  --status-background: rgb(147 51 234 / 16%);
  --status-color: #6b21a8;
}
.task-status[data-status="等待重试"] {
  --status-background: rgb(249 115 22 / 18%);
  --status-color: #9a3412;
}
.task-status[data-status="排队中"] {
  --status-background: rgb(234 179 8 / 20%);
  --status-color: #713f12;
}
.task-status[data-status="执行中"] {
  --status-background: rgb(14 165 233 / 17%);
  --status-color: #075985;
}
.task-status[data-status="成功"] {
  --status-background: rgb(34 197 94 / 16%);
  --status-color: #166534;
}
.task-status[data-status="取消中"] {
  --status-background: rgb(219 39 119 / 16%);
  --status-color: #9d174d;
}
.task-status[data-status="已跳过"] {
  --status-background: rgb(20 184 166 / 16%);
  --status-color: #115e59;
}
.task-status[data-status="失败"] {
  --status-background: rgb(239 68 68 / 16%);
  --status-color: #991b1b;
}
.dispatch-action-trigger {
  display: inline-flex;
}

:global(.dispatch-actions-popper .dispatch-action-delete) {
  color: var(--el-color-danger);
}

/* 下拉层挂在 body，通过全局类名限定动画范围。 */
@media (prefers-reduced-motion: no-preference) {
  :global(.dispatch-actions-popper .el-dropdown-menu__item) {
    animation: dispatch-action-enter 130ms ease-out both;
  }
  :global(.dispatch-actions-popper .el-dropdown-menu__item:nth-child(2)) { animation-delay: 30ms; }
  :global(.dispatch-actions-popper .el-dropdown-menu__item:nth-child(3)) { animation-delay: 60ms; }
  :global(.dispatch-actions-popper .el-dropdown-menu__item:nth-child(4)) { animation-delay: 90ms; }
  :global(.dispatch-actions-popper .el-dropdown-menu__item:nth-child(5)) { animation-delay: 120ms; }
}

@keyframes dispatch-action-enter {
  from { opacity: 0; transform: translateY(-4px); }
  to { opacity: 1; transform: translateY(0); }
}
.mapping-hint {
  width: 100%;
  margin-top: 4px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.4;
}
.task-error {
  display: flex;
  align-items: center;
  gap: 8px;
}
.task-error-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.toolbar {
  margin-bottom: 8px;
}
.batch-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.ws-status {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 4px;
}
.ws-status.on {
  background: #e1f3d8;
  color: #67c23a;
}
.ws-status.off {
  background: #f4f4f5;
  color: #909399;
}
.json-preview {
  display: block;
  max-width: 100%;
  padding: 0;
  overflow: hidden;
  border: 0;
  background: transparent;
  font-size: 12px;
  color: var(--el-color-primary);
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
}
.json-preview:hover {
  text-decoration: underline;
}
.json-content {
  font-family: monospace;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 60vh;
  margin: 0;
  padding: 16px;
  overflow: auto;
  border-radius: 6px;
  background: var(--el-fill-color-light);
  font-size: 13px;
  line-height: 1.6;
}
.muted {
  font-size: 11px;
  color: #909399;
}
.hint {
  margin-left: 8px;
  font-size: 12px;
  color: #909399;
}
</style>
