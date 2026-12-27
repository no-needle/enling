<template>
  <div class="management-page">
    <el-form :inline="true" class="toolbar" @submit.prevent="load()">
      <el-form-item label="关键词">
        <el-input
          v-model="filter.q"
          clearable
          :placeholder="grouped ? '组号、任务 ID、错误、参数' : '任务 ID、错误、任务参数'"
        />
      </el-form-item>
      <el-form-item label="工作流">
        <el-input v-model="filter.workflow" clearable placeholder="名称或 ID" />
      </el-form-item>
      <el-form-item label="应用">
        <el-select v-model="filter.job" multiple clearable filterable collapse-tags collapse-tags-tooltip
          :reserve-keyword="false" placeholder="全部应用">
          <el-option v-for="a in filterApps" :key="a.id" :label="a.label" :value="a.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="设备">
        <el-select v-model="filter.device_id" multiple clearable filterable collapse-tags collapse-tags-tooltip
          :reserve-keyword="false" placeholder="选择或输入 ID" allow-create
          :loading="loadingDevices" @visible-change="loadFilterDevices">
          <el-option v-for="d in filterDevices" :key="d.id" :label="d.label" :value="d.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="状态">
        <el-select v-model="filter.status" multiple clearable filterable collapse-tags collapse-tags-tooltip
          :reserve-keyword="false" placeholder="全部状态">
          <el-option v-for="s in statuses" :key="s" :label="s" :value="s" />
        </el-select>
      </el-form-item>
      <el-form-item class="query-actions">
        <el-button type="primary" plain native-type="submit">查询</el-button>
        <el-button @click="resetFilters">清空筛选</el-button>
        <el-button type="primary" @click="openCreate">创建任务</el-button>
      </el-form-item>
    </el-form>

    <div class="batch-bar">
      <WorkflowBuilder v-if="hasPerm('dispatch:write')" @created="showWorkflow" />
      <span class="ws-status" :title="syncError" :class="wsOk && !syncError ? 'on' : 'off'">
        {{ syncError ? '同步重试' : wsOk ? '实时连接' : '实时断开' }}
      </span>
      <el-switch v-model="grouped" active-text="任务组" inactive-text="普通列表" @change="switchView" />
      <template v-if="selectedGroups.length">
        <span>已选 {{ selectedGroups.length }} 组</span>
        <el-button size="small" @click="groupIds.clear()">清空选择</el-button>
        <el-button type="danger" size="small" :loading="deletingGroups"
          @click="deleteGroups(selectedGroups)">批量删除任务组</el-button>
      </template>
      <template v-else>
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
      </template>
    </div>

    <el-alert v-if="listError" :title="listError" type="error" :closable="false" />
    <!-- 只让表体滚动，查询栏、批量操作、表头和分页都留在可视范围内。 -->
    <div class="grid-body">
    <el-table
      ref="taskTable"
      height="100%"
      scrollbar-always-on
      :data="visibleRows"
      :span-method="workflowSpan"
      :row-key="row => row.workflow_id ? row.workflow_id + '/' + row.task_id : row.task_id"
      v-loading="loading"
      :empty-text="hasActiveFilter ? '没有符合当前筛选条件的任务' : '暂无任务'"
      border
      stripe
      @selection-change="onSel"
    >
      <!-- 组号和任务号分开选择。收起时仍可删除整组，不能把组头的空任务号发送给单任务接口。 -->
      <el-table-column v-if="grouped" width="46" align="center">
        <template #header>
          <el-checkbox v-if="groupHeaders.length" aria-label="全选本页任务组" title="全选本页任务组"
            :disabled="!!selected.length || deletingGroups || !hasPerm('dispatch:write')"
            :model-value="selectedGroups.length === groupHeaders.length"
            :indeterminate="selectedGroups.length > 0 && selectedGroups.length < groupHeaders.length"
            @change="selectPageGroups" />
          <el-checkbox v-else aria-label="全选本页独立任务" :disabled="!visibleRows.length"
            :model-value="!!visibleRows.length && selected.length === visibleRows.length"
            :indeterminate="selected.length > 0 && selected.length < visibleRows.length"
            @change="checked => selected = checked ? [...visibleRows] : []" />
        </template>
        <template #default="{ row }">
          <el-checkbox v-if="row.header" :aria-label="'选择任务组 ' + row.workflow_name"
            :disabled="!!selected.length || deletingGroups || !hasPerm('dispatch:write')"
            :model-value="groupIds.has(row.workflow_id)"
            @change="checked => checked ? groupIds.add(row.workflow_id) : groupIds.delete(row.workflow_id)" />
          <el-checkbox v-else :aria-label="'选择任务 ' + row.task_id" :model-value="selected.includes(row)"
            :disabled="row.historical || !!selectedGroups.length || deletingGroups"
            @change="checked => selectStep(row, checked)" />
        </template>
      </el-table-column>
      <el-table-column v-else type="selection" width="42" />
      <el-table-column v-if="grouped" label="关系" width="118">
        <template #default="{ row }">
          <div v-if="row.header" class="workflow">
            <el-button link type="primary" @click="toggleGroup(row.workflow_id)">
              {{ expanded.has(row.workflow_id) ? '收起 ▾' : '展开 ▸' }} {{ row.workflow_name }}
            </el-button>
            <span>{{ row.shop_key }}</span>
            <el-tag size="small" :type="row.status === '已完成' ? 'success' : row.failed.length ? 'danger' : row.active ? 'warning' : 'info'">{{ row.status }}</el-tag>
            <span>已结束 {{ row.finished }}/{{ row.count }}</span>
            <code>{{ row.workflow_id }}</code>
            <template v-if="hasPerm('dispatch:write')">
              <el-button link type="primary" @click="renameWorkflow(row)">改名</el-button>
              <el-button v-if="row.failed.length" link type="primary" @click="groupAction(row, 'resume')">重试失败步骤</el-button>
              <el-button v-if="row.active" link type="danger" @click="groupAction(row, 'cancel')">取消整组</el-button>
            </template>
          </div>
          <div v-else-if="row.payload?._dag">
            步骤 {{ row.payload._dag.number }}
            <small style="display:block;color:#53627a">{{ row.payload._dag.after.length ? '前置 '+row.payload._dag.after.join('、') : '入口' }}</small>
          </div>
          <span v-else>{{ row.upstream_task_id ? '↳ 下游' : row.workflow_id ? '入口' : '独立' }}</span>
        </template>
      </el-table-column>
      <!-- 分页请求的偏移量加上当前行位置，翻页后继续编号。 -->
      <el-table-column type="index" :index="(page - 1) * pageSize + 1" label="序号" width="70" align="center" />
      <el-table-column prop="task_id" label="task_id" min-width="150" />
      <el-table-column label="关联任务" min-width="125">
        <template #default="{ row }">
          <!-- 任务参数也会记录关联 ID，用关键词筛选会混入来源任务，直接按目标 ID 查看详情。 -->
          <el-button v-if="row.payload?.upstream_task_id" link type="primary" @click="viewPayload(row.payload.upstream_task_id)">查看上游</el-button>
          <el-button v-if="row.payload?.downstream_task_id" link type="primary" @click="viewPayload(row.payload.downstream_task_id)">查看下游</el-button>
        </template>
      </el-table-column>
      <el-table-column label="应用" width="140">
        <template #default="{ row }">
          <div>{{ appDisplayName(row.job) }}</div>
          <div v-if="row.payload?._split" class="muted">
            {{ row.job === 'kwaixiaodian_video_page' ? row.payload.item.day + ' 第' + row.payload.item.number + '页' : '第 ' + (row.payload.item_index + 1) + ' 项' }}
          </div>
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
          <span :title="deviceHint(row)">{{ deviceLabel(row) }}</span>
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
          <el-popover v-if="row.status === '排队中'" trigger="hover" :width="380" placement="left"
            :show-after="300" @show="showQueueInfo(row)">
            <template #reference>
              <span class="task-status queue-help" :data-status="row.status">{{ row.status }} ⓘ</span>
            </template>
            <strong>排队原因与设备占用</strong>
            <div class="queue-detail">
              <div v-if="queueTip">{{ queueTip }}</div>
              <div v-for="item in queueDevices" :key="item.device_id" class="queue-device">
                <b>{{ item.device_id }}</b> · {{ item.reason }}
                <div>本应用剩余名额 {{ item.free }}/{{ item.limit }}</div>
                <div v-if="item.running.length">占用任务 {{ item.running.join('、') }}</div>
              </div>
            </div>
          </el-popover>
          <span v-else class="task-status" :data-status="row.status">{{ row.status }}</span>
        </template>
      </el-table-column>
      <el-table-column label="执行输出" min-width="132">
        <template #default="{ row }">
          <el-button v-if="row.output_summary" link :type="outputTone(row.output_summary)"
            @click.stop="openOutput(row.task_id, row.output_run_id)">{{ outputLabel(row.output_summary) }} ↗</el-button>
          <span v-else class="muted">—</span>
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
          <span v-if="row.historical" class="muted">历史批次</span>
          <button v-else type="button" class="json-preview" aria-label="查看任务详情" @click.stop="viewPayload(row.task_id)">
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
          <span v-if="row.header">
            <el-button v-if="hasPerm('dispatch:write')" link type="danger" :disabled="deletingGroups"
              @click="deleteGroups([row])">删除整组</el-button>
          </span>
          <el-button v-else-if="row.historical" link @click="openTaskRuns(row)">历史记录</el-button>
          <el-dropdown v-else trigger="hover" placement="bottom-start" :show-timeout="100" :hide-timeout="180"
            :persistent="false" popper-class="dispatch-actions-popper">
            <span class="dispatch-action-trigger" aria-label="任务操作">
              <el-button
                size="small"
                type="primary"
                :disabled="['执行中', '取消中', '重启中'].includes(row.status) || (row.status === '成功' && (row.job === 'feishu_prepare_product' || row.job === 'doudian_prepare_feishu' || row.payload?.downstream_task_id))"
                @click.stop="onRunNow(row)"
              >立即执行</el-button>
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item @click="openTaskRuns(row)">执行记录</el-dropdown-item>
                <el-dropdown-item :disabled="!['计划中', '排队中'].includes(row.status)" @click="onPause(row)">暂停</el-dropdown-item>
                <el-dropdown-item :disabled="['取消中', '重启中'].includes(row.status)" @click="onRequeue(row)">重启</el-dropdown-item>
                <el-dropdown-item :disabled="['成功', '失败', '取消中'].includes(row.status)" @click="onCancel(row)">取消</el-dropdown-item>
                <el-dropdown-item divided class="dispatch-action-delete" :disabled="['执行中', '取消中', '重启中'].includes(row.status)" @click="onDelete(row)">删除</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
      </el-table-column>
    </el-table>
    </div>
    <div class="task-pagination">
      <span>共 {{ Math.max(1, Math.ceil(total / pageSize)) }} 页</span>
      <el-pagination
        :current-page="page"
        :page-size="pageSize"
        :page-sizes="pageSizes"
        :pager-count="5"
        :total="total"
        layout="total, sizes, prev, pager, next, jumper"
        @update:current-page="goPage"
        @update:page-size="changePageSize"
      />
    </div>

    <el-dialog v-model="showPayload" :title="detailTask ? '任务详情 · ' + detailTask.task_id : '任务详情'"
      width="min(760px, 92vw)" destroy-on-close>
      <div v-if="detailTask" class="detail-summary">
        <strong>{{ appDisplayName(detailTask.job) }}</strong>
        <span class="task-status" :data-status="detailTask.status">{{ detailTask.status }}</span>
        <span :title="deviceHint(detailTask)">设备 {{ deviceLabel(detailTask) }}</span>
        <el-button link type="primary" @click="openTaskRuns(detailTask)">执行记录</el-button>
      </div>
      <el-alert v-if="detailTask?.error" type="warning" :title="detailTask.error" :closable="false" />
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
          <el-button type="primary" :disabled="detailLoading || !detailTask" @click="copyPayload">复制 JSON</el-button>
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
        <el-table-column prop="status" label="任务状态" min-width="90" />
        <el-table-column label="执行输出" min-width="132">
          <template #default="{ row }">
            <el-button v-if="row.output_summary" link :type="outputTone(row.output_summary)"
              @click.stop="openOutput(runsTaskId, row.id)">{{ outputLabel(row.output_summary) }} ↗</el-button>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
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

    <el-dialog v-model="showOutput" title="执行输出" width="min(760px, 94vw)" append-to-body destroy-on-close>
      <div v-loading="outputLoading" style="min-height: 90px">
        <template v-if="outputData">
          <div class="detail-summary">
            <el-tag :type="outputTone(outputData.执行结果)">{{ outputData.执行结果 }}</el-tag>
            <span class="muted">批次 {{ outputRun }}</span>
            <el-link v-if="productUrl" :href="productUrl" target="_blank" rel="noopener noreferrer" type="primary">打开商品 ↗</el-link>
          </div>
          <pre class="json-content" tabindex="0">{{ outputText }}</pre>
        </template>
      </div>
      <template #footer>
        <el-button @click="showOutput = false">关闭</el-button>
        <el-button type="primary" :disabled="!outputData" @click="copyText(outputText, '已复制执行输出')">复制输出</el-button>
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
        <el-form-item label="工作流名称">
          <el-input v-model="form.workflow_name" maxlength="255" clearable placeholder="可选，留空沿用原有分组规则" />
        </el-form-item>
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
              :label="optionLabel(a.display_name, a.job_name)"
              :value="a.job_name"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="!form.downstream_job" label="env_packages">
          <el-input v-model="form.env_packages_text" placeholder="选应用后自动填充，可改" />
        </el-form-item>
        <el-form-item :label="form.downstream_job ? '下游账号组' : '账号组'">
          <el-select
            v-model="form.shop_key"
            clearable
            filterable
            placeholder="可选，选择店铺或 BI 等业务账号组"
            style="width: 100%"
            @change="onShopChange"
          >
            <el-option
              v-for="s in compatibleShops"
              :key="s.shop_key"
              :label="`${s.name} (${s.channel || s.shop_key})`"
              :value="s.shop_key"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.shop_key && !form.job?.startsWith('feishu_kwai_')" :label="form.downstream_job ? '下游账号' : '账号'">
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
            :reserve-keyword="false"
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
              :label="optionLabel(d.display_name, d.device_id)"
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
          <el-select v-model="form.expire_unit" filterable style="width: 100px; margin-left: 8px">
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
            <el-select v-model="form.cron_mode" filterable>
              <el-option label="每隔几分钟" value="interval" />
              <el-option label="每天定时" value="daily" />
              <el-option label="每周定时" value="weekly" />
              <el-option label="自定义表达式" value="custom" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="form.cron_mode === 'interval'" label="执行间隔" required>
            <el-select v-model="form.cron_interval" filterable>
              <el-option v-for="minutes in cronIntervals" :key="minutes"
                :label="`每 ${minutes} 分钟`" :value="minutes" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="form.cron_mode === 'weekly'" label="执行日期" required>
            <el-select v-model="form.cron_days" multiple filterable :reserve-keyword="false" placeholder="选择星期">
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
        <el-form-item v-if="!form.downstream_job && !form.split" label="上游应用">
          <el-select v-model="form.upstream_job" clearable filterable placeholder="可选，成功后创建当前任务"
            @change="form.upstream_result_key = (form.upstream_job === 'feishu_prepare_product') ? 'task_param' : ''">
            <el-option
              v-if="['doudian_publish', 'pdd_publish', 'tmall_publish'].includes(form.job)"
              label="飞书上架数据准备"
              value="feishu_prepare_product"
            />
            <el-option v-for="app in apps.filter((item) => item.job_name !== 'doudian_prepare_feishu' && item.job_name !== 'feishu_prepare_product')" :key="app.job_name"
              :label="optionLabel(app.display_name, app.job_name)" :value="app.job_name" />
          </el-select>
        </el-form-item>
        <template v-if="form.upstream_job && form.upstream_job !== 'feishu_prepare_product'">
          <el-form-item label="上游运行设备">
            <el-select v-model="form.upstream_device_ids" multiple filterable clearable :reserve-keyword="false" placeholder="可选，留空由可用 Worker 领取">
              <el-option v-for="device in devices" :key="device.device_id"
                :label="optionLabel(device.display_name, device.device_id)" :value="device.device_id" />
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
        <el-form-item v-if="!form.upstream_job && !form.downstream_job && form.job !== 'kwaixiaodian_video_collect'" label="任务裂变">
          <el-switch v-model="form.split" />
        </el-form-item>
        <template v-if="form.split">
          <el-form-item label="裂变方式">
            <el-radio-group v-model="form.splitMode">
              <el-radio-button value="list">按列表</el-radio-button>
              <el-radio-button value="pages">按总页数</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <template v-if="form.splitMode === 'pages'">
            <el-form-item label="总页数路径" required>
              <el-input v-model.trim="form.pageField" placeholder="例如 data.total_pages，填写总页数字段路径" />
            </el-form-item>
            <el-form-item label="起始页">
              <el-checkbox v-model="form.skipFirst">入口已保存第一页，从第 2 页开始</el-checkbox>
              <div>总计 100 页时生成 {{ form.skipFirst ? 99 : 100 }} 个子任务，子任务从 item.page 读取页码。</div>
            </el-form-item>
          </template>
          <el-form-item v-else label="结果列表路径" required>
            <el-input v-model.trim="form.splitField" placeholder="例如 data.records 或 items" />
          </el-form-item>
          <el-form-item v-if="form.splitMode === 'list'" label="唯一字段">
            <el-input v-model.trim="form.splitKey" placeholder="例如 record_id，留空按完整内容去重" />
          </el-form-item>
          <el-form-item label="子任务应用" required>
            <el-select v-model="form.splitJob" filterable placeholder="选择执行每个子任务的应用">
              <el-option v-for="app in splitApps" :key="app.job_name" :label="app.display_name || app.job_name" :value="app.job_name" />
            </el-select>
          </el-form-item>
          <el-form-item label="全部成功后">
            <el-select v-model="form.splitAfter" multiple clearable filterable placeholder="可选择多个汇总应用">
              <el-option v-for="app in splitApps" :key="app.job_name" :disabled="app.job_name === form.splitJob" :label="app.display_name || app.job_name" :value="app.job_name" />
            </el-select>
          </el-form-item>
        </template>
        <el-form-item v-if="!form.upstream_job && !form.split && form.job !== 'kwaixiaodian_video_collect'" label="下游应用">
          <el-select v-model="form.downstream_job" clearable filterable placeholder="可选，当前任务成功后创建">
            <el-option v-for="app in apps" :key="app.job_name" :label="optionLabel(app.display_name, app.job_name)" :value="app.job_name" />
          </el-select>
        </el-form-item>
        <template v-if="form.downstream_job">
          <el-form-item label="下游运行设备">
            <el-select v-model="form.downstream_device_ids" multiple filterable clearable :reserve-keyword="false" placeholder="留空由可用 Worker 领取">
              <el-option v-for="device in devices" :key="device.device_id"
                :label="optionLabel(device.display_name, device.device_id)" :value="device.device_id" />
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
        <el-alert v-if="form.job === 'kwaixiaodian_video_collect'" :closable="false" type="info"
          title="选择快手店铺和员工账号。默认采集前天、昨天的首页，剩余页自动拆分，全部成功后才执行两个飞书任务。仅采集请把 sync_video 和 check_delivery 都设为 false。补采请填写 start_date 和 end_date（YYYY-MM-DD）。" />
        <PluginFields v-if="form.job?.startsWith('plugin_')" ref="pluginFields" :key="form.job" :job="form.job" :defaults="form.payload_text" />
        <el-form-item v-else label="任务参数 JSON" required>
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
import WorkflowBuilder from './WorkflowBuilder.vue'
import PluginFields from './PluginFields.vue'
/** 任务列表和关联任务共用详情弹窗，查看单条任务时保留当前筛选、页码和勾选。 */
defineOptions({ name: 'DispatchView' })

import { computed, onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue' // Vue 管理表单与缓存页面的生命周期。
import { useRoute } from 'vue-router' // 读取总览跳转携带的筛选条件。
import { ElMessage, ElMessageBox } from 'element-plus' // 展示操作结果和确认提示。
import { hasPerm } from '../auth'
import JsonNode from '../components/JsonNode.vue'
import {
  grouped,
  allApps,
  applyTaskResponse,
  applyWsEvent,
  appliedFilter,
  enterPage,
  ensureApps,
  filter,
  hasActiveFilter,
  leavePage,
  listError,
  syncError,
  load,
  loadPage,
  loading,
  page,
  pageSize,
  pageSizes,
  resetFilters,
  scheduleSocketRefresh,
  rows,
  total,
  wsOk,
} from '../stores/dispatchList'
import { formatDateTime, formatUnixSeconds } from '../utils/datetime'
import {
  batchDispatch,
  cancelDispatch,
  createDispatch,
  deleteDispatch,
  fetchDispatch,
  fetchQueueInfo,
  fetchDispatchLog,
  fetchDispatchRuns,
  fetchRunOutput,
  listApps,
  listDevices,
  listShops,
  pauseDispatch,
  requeueDispatch,
  runNowDispatch,
  updateDispatchPayload,
} from '../api'

const statuses = ['计划中', '等待上游', '等待重试', '排队中', '已暂停', '执行中', '取消中', '重启中', '成功', '已跳过', '失败']
const creating = ref(false)
const pluginFields = ref(null)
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
const canReadTaskLogs = computed(() => hasPerm('dispatch:read') && hasPerm('log:read'))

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

const showOutput = ref(false)
const outputLoading = ref(false)
const outputData = ref(null)
const outputRun = ref('')
const outputText = computed(() => JSON.stringify(outputData.value, null, 2))
// 只将抖店买家页显示为可点击链接，其他返回值按纯文本处理。
const productUrl = computed(() => {
  const link = outputData.value?.商品链接
  return typeof link === 'string' && link.startsWith('https://haohuo.jinritemai.com/') ? link : ''
})
// 已保存的旧批次只统一展示名称，保留原始进度和错误次数。
function outputLabel(label) {
  return label === '待核验' ? '审核中' : label
}
function outputTone(label) {
  if (outputLabel(label) === '审核中') return 'warning'
  if (['上架成功', '飞书查询成功'].includes(label)) return 'success'
  if (['审核驳回', '核验失败', '飞书查询失败'].includes(label)) return 'danger'
  return 'primary'
}

let outputRequest = 0
async function openOutput(taskId, runId) {
  // 快速切换两次查询时，旧请求不能覆盖新选择的批次。
  const request = ++outputRequest
  outputRun.value = runId
  outputData.value = null
  showOutput.value = outputLoading.value = true
  try {
    const result = await fetchRunOutput(taskId, runId)
    if (request === outputRequest) outputData.value = { ...result, 执行结果: outputLabel(result.执行结果) }
  } catch (error) {
    if (request !== outputRequest || !showOutput.value) return
    showOutput.value = false
    ElMessage.error(error?.response?.data?.detail || '读取执行输出失败')
  } finally {
    if (request === outputRequest) outputLoading.value = false
  }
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
const queueTip = ref('')
const queueDevices = ref([])
let queueRequest = 0
let queueTimer
async function showQueueInfo(row) {
  // 鼠标快速划过多行时仅展示最后一次查询，旧响应不能串到其他任务。
  const request = ++queueRequest
  queueTip.value = '正在查询…'
  queueDevices.value = []
  try {
    const info = await fetchQueueInfo(row.task_id)
    if (request !== queueRequest) return
    if (info.status !== '排队中') {
      queueTip.value = '任务已变为' + info.status
      scheduleSocketRefresh()
      return
    }
    queueDevices.value = info.devices
    queueTip.value = info.devices.length ? '' : '没有已登记的设备，请检查 Worker 心跳'
  } catch (error) {
    if (request === queueRequest) queueTip.value = error?.response?.data?.detail || '读取排队原因失败'
  }
}

const taskTable = ref(null)
const selected = ref([])
const apps = ref([])
const shops = ref([])
const devices = ref([])
const deviceDirectory = ref(null)
const loadingDevices = ref(false)
let pageVisible = true
const route = useRoute()

function optionLabel(name, id) {
  return name && name !== id ? `${name} (${id})` : id
}

// Element Plus 默认按选项文字搜索。带上编号既能搜索中文名称，也能搜索设备或应用 ID。
// 目录里可能已没有历史任务的应用或设备，仍保留列表出现过的值和用户已选值。
function filterOptions(items, key, extra) {
  const options = new Map(items.map(item => [item[key], optionLabel(item.display_name, item[key])]))
  for (const id of extra) {
    if (id && !options.has(id)) options.set(id, id)
  }
  return Array.from(options, ([id, label]) => ({ id, label }))
}

const filterApps = computed(() => filterOptions(allApps.value, 'job_name', [
  ...filter.job, ...rows.value.map(row => row.job),
]))
const filterDevices = computed(() => filterOptions(deviceDirectory.value || [], 'device_id', [
  ...filter.device_id,
  ...rows.value.flatMap(row => [row.device_id, row.executed_device_id, ...(row.device_ids || [])]),
]))

async function loadFilterDevices(open) {
  // 筛选要包含已停用设备，和创建时的可用设备目录分开，首次展开再加载。
  if (!open || deviceDirectory.value || loadingDevices.value || !hasPerm('device:read')) return
  loadingDevices.value = true
  try {
    deviceDirectory.value = await listDevices()
  } catch {
    ElMessage.warning('设备目录加载失败，仍可输入设备 ID 查询')
  } finally {
    loadingDevices.value = false
  }
}
const form = reactive({
  workflow_name: '',
  job: '',
  env_packages_text: '',
  priority: 0,
  assign_device: false,
  split: false, splitMode: 'list', pageField: 'total_pages', skipFirst: false, splitField: 'items', splitKey: '', splitJob: '', splitAfter: [],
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
  // 历史副本没有店铺快照，详情按当前账号管理的数据补齐 JSON。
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
    syncTaskFromResponse(previousRow, updated)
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

async function viewPayload(taskId) {
  setJsonExpanded(null)
  editingPayload.value = false
  detailTask.value = null
  detailShops.value = []
  showPayload.value = true
  const request = ++detailRequest
  detailLoading.value = true
  try {
    // 会话缓存与实时通知可能只有列表字段。查看和编辑都使用该任务的完整参数。
    const task = await fetchDispatch(taskId)
    if (request !== detailRequest) return
    detailTask.value = task
    if (task.payload?.legacy_source_id && !task.payload?.shop_info) {
      const items = await listShops()
      if (request === detailRequest) detailShops.value = items
    }
  } catch (error) {
    if (request === detailRequest) {
      if (!detailTask.value) {
        showPayload.value = false
        ElMessage.error(error?.response?.status === 404 ? '任务已删除' : '读取任务参数失败')
      } else {
        ElMessage.warning(error?.response?.status === 403 ? '当前账号无权查看店铺登录信息' : '读取店铺账号失败')
      }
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

// 首页按内置规则处理。通用列表入口只允许选择其它已启用应用。
// 通用应用保留所有渠道，已有平台脚本仅列出自身可处理的店铺。
const compatibleShops = computed(() => {
  const job = form.downstream_job || form.job
  const channel = { doudian_publish: '抖音', pdd_publish: '拼多多', tmall_publish: '天猫' }[job]
  if (channel) return shops.value.filter(shop => !shop.channel || shop.channel === channel)
  if (job === 'kwaixiaodian_video_collect' || job?.startsWith('feishu_kwai_')) {
    return shops.value.filter(shop => ['快手', '快手小店'].includes(shop.channel))
  }
  return shops.value
})
watch(compatibleShops, choices => {
  if (form.shop_key && !choices.some(shop => shop.shop_key === form.shop_key)) {
    form.shop_key = ''
    onShopChange()
  }
})

const splitApps = computed(() => apps.value.filter(a => a.job_name !== form.job))
function onAppChange(jobName) {
  Object.assign(form, { split: false, splitMode: 'list', pageField: 'total_pages', skipFirst: false, splitJob: '', splitAfter: [], splitField: 'items', splitKey: '' })
  if (jobName === 'kwaixiaodian_video_collect') form.downstream_job = ''
  if (jobName === 'feishu_query_records' && !form.upstream_job && !form.downstream_job) {
    form.split = true
    form.splitKey = 'record_id'
  }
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
        app.job_name !== 'kwaixiaodian_video_page'
        && app.job_name !== 'doudian_prepare_feishu'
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

function goPage(targetPage) {
  return loadPage(targetPage, { ...appliedFilter })
}

function changePageSize(size) {
  return loadPage(1, { ...appliedFilter }, { size })
}

// 周期任务回到计划中时，执行设备属于上个批次，不能让用户误以为下次也锁定这台机器。
const waitingStatuses = new Set(['计划中', '等待上游', '等待重试', '排队中', '已暂停'])

function candidateDevices(row) {
  return row.device_ids?.join('、') || row.device_id || '任意'
}

function deviceLabel(row) {
  return row.executed_device_id && !waitingStatuses.has(row.status) ? row.executed_device_id : candidateDevices(row)
}

function deviceHint(row) {
  const candidates = '候选设备 ' + candidateDevices(row)
  if (!row.executed_device_id) return candidates
  const label = waitingStatuses.has(row.status) ? '上次执行设备' : '实际执行设备'
  return label + ' ' + row.executed_device_id + ' · ' + candidates
}

async function onCreate() {
  let payload = {}
  try {
    if (form.job?.startsWith('plugin_')) {
      if (!pluginFields.value) throw Error('插件配置尚未加载')
      payload = pluginFields.value.payload(form.assign_device ? form.device_ids : [])
    } else payload = JSON.parse(form.payload_text || '{}')
  } catch (err) {
    if (form.job?.startsWith('plugin_')) return ElMessage.error(err.message)
    ElMessage.error('任务参数不是合法 JSON')
    return
  }
  if (form.split) {
    // 分开保存两种路径，切换到分页时不携带列表的去重键。
    const pages = form.splitMode === 'pages'
    const field = pages ? form.pageField : form.splitField
    if (!field || !form.splitJob || !payload || Array.isArray(payload) || typeof payload !== 'object') {
      ElMessage.warning('请填写结果字段路径、子任务应用和有效的 JSON 对象')
      return
    }
    payload.fanout = {
      field, job: form.splitJob, after: form.splitAfter,
      ...(pages ? { mode: 'pages', start_page: form.skipFirst ? 2 : 1 } : { key: form.splitKey }),
    }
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
    const created = await createDispatch({
      workflow_name: form.workflow_name.trim(),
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
    form.workflow_name = ''
    if (created.deduplicated) ElMessage.info('已存在相同任务，沿用 ' + created.task_id)
    else ElMessage.success('已创建')
    showCreate.value = false
    scheduleSocketRefresh()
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

/** 写接口成功后同步列表；详情抽屉若开着同一条任务也一起刷新。 */
function syncTaskFromResponse(row, task) {
  applyTaskResponse(row, task)
  if (task?.task_id && detailTask.value?.task_id === task.task_id) {
    detailTask.value = { ...detailTask.value, ...task }
  }
}

async function onPause(row) {
  try {
    syncTaskFromResponse(row, await pauseDispatch(row.task_id))
    ElMessage.success('已暂停')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '暂停失败')
  }
}

async function onCancel(row) {
  try {
    const task = await cancelDispatch(row.task_id)
    syncTaskFromResponse(row, task)
    ElMessage.success(task.status === '取消中' ? '已请求取消，等待设备停止' : '已取消')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '取消失败')
  }
}

// 重启无法撤回平台已经收到的商品，人工重试前提醒核对，批量操作也使用同一判断。
function publishWarning(tasks) {
  if (tasks.some(row => ['doudian_publish', 'tmall_publish', 'pdd_publish'].includes(row.job)
    && row.status === '执行中')) return '正在上架的任务中断后需核验结果，不会自动重新上架。'
  if (tasks.some(row => row.error?.includes('待核验') || row.error?.includes('未获设备确认')))
    return '存在结果不明的任务，请确认平台和飞书中没有重复商品后再执行。'
  return ''
}

async function onRunNow(row) {
  try {
    const warning = publishWarning([row])
    if (warning) await ElMessageBox.confirm(warning, '确认立即执行', { type: 'warning' })
    syncTaskFromResponse(row, await runNowDispatch(row.task_id))
    ElMessage.success('已立即入队，等待设备领取')
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '立即执行失败')
  }
}

async function onRequeue(row) {
  try {
    const warning = publishWarning([row])
    if (warning) await ElMessageBox.confirm(warning, '确认重启', { type: 'warning' })
    const task = await requeueDispatch(row.task_id)
    syncTaskFromResponse(row, task)
    ElMessage.success(task.status === '重启中' ? '已请求重启，等待设备停止原任务' : '已重启入队')
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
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

// 折叠状态按组号保存，后台刷新和同一计划的不同轮次不会互相覆盖。
const expanded = reactive(new Set())
const groupIds = reactive(new Set())
const deletingGroups = ref(false)
function showWorkflow(id) {
  // 清除旧页面条件并定位新组，避免被上次查询的设备或状态过滤掉。
  Object.assign(filter,{workflow:id,q:'',job:[],device_id:[],status:[]})
  grouped.value=true
  expanded.add(id)
  switchView()
}
function switchView() {
  groupIds.clear()
  selected.value = []
  taskTable.value?.clearSelection()
  rows.value = []
  load()
}
function toggleGroup(id) {
  if (expanded.has(id)) expanded.delete(id)
  else expanded.add(id)
}
function workflowSpan({ row, columnIndex }) {
  // 合并说明栏到错误列，保留固定操作列和勾选列的位置。
  if (!row.header || columnIndex === 0) return
  if (columnIndex === 1) return [1, 14]
  if (columnIndex < 15) return [0, 0]
}
const visibleRows = computed(() => {
  if (!grouped.value) return rows.value
  const groups = new Map()
  for (const step of rows.value) {
    const key = step.workflow_id || step.task_id
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(step)
  }
  return [...groups.values()].flatMap(steps => {
    const first = steps[0]
    if (!first.workflow_id) return steps
    const failed = steps.filter(s => s.status === '失败' && s.error !== 'cancelled' && !s.historical)
    const finished = steps.filter(s => ['成功', '失败', '已跳过', '已取消', '超时'].includes(s.status)).length
    const active = steps.some(s => !s.historical && ['计划中', '等待上游', '排队中', '执行中', '已暂停', '等待重试', '重启中'].includes(s.status))
    const status = steps.some(s => s.status === '失败' && s.error !== 'cancelled' || s.status === '超时') ? '有失败'
      : finished < steps.length ? '进行中' : steps.some(s => s.error === 'cancelled' || s.status === '已取消') ? '已取消' : '已完成'
    const running = steps.some(s => !s.historical && ['执行中', '取消中', '重启中'].includes(s.status))
    const header = { ...first, header: true, running, error: '', task_id: '', failed, active, finished, count: steps.length, status }
    return expanded.has(first.workflow_id) ? [header, ...steps] : [header]
  })
})
const groupHeaders = computed(() => visibleRows.value.filter(row => row.header))
const selectedGroups = computed(() => groupHeaders.value.filter(row => groupIds.has(row.workflow_id)))

function selectPageGroups(checked) {
  groupIds.clear()
  if (checked) groupHeaders.value.forEach(row => groupIds.add(row.workflow_id))
}

function selectStep(row, checked) {
  if (checked) selected.value.push(row)
  else selected.value = selected.value.filter(item => item !== row)
}

// 分页和筛选后不能操作不可见的组。静默刷新按稳定组号保留选择，折叠后清除隐藏步骤。
watch(visibleRows, current => {
  if (!grouped.value) return
  const visibleIds = new Set(current.filter(row => row.header).map(row => row.workflow_id))
  for (const id of groupIds) if (!visibleIds.has(id)) groupIds.delete(id)
  const steps = new Set(current.filter(row => !row.header && !row.historical))
  selected.value = selected.value.filter(row => steps.has(row))
})

async function deleteGroups(groups) {
  if (!groups.length || deletingGroups.value) return
  if (groups.some(row => row.running)) {
    ElMessage.warning('所选组内有执行中、取消中或重启中的任务，请等任务结束后再删除')
    return
  }
  // 在弹窗出现前固定本次要删除的组号，实时刷新不能扩大删除范围。
  const ids = groups.map(row => row.workflow_id)
  const target = groups.length === 1 ? '「' + groups[0].workflow_name + '」（' + ids[0] + '）' : ids.length + ' 个任务组'
  const note = groups.some(row => row.schedule_type === 'cron' && !row.historical)
    ? '包含未执行的定时入口，删除后将停止该计划。' : ''
  deletingGroups.value = true
  try {
    await ElMessageBox.confirm('确定删除' + target + '？组内任务及关联日志将一并删除，无法撤销。'
      + note + '历史轮次保留定时计划及入口日志。', '删除任务组',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' })
    const result = await batchDispatch({ action: 'delete', workflow_ids: ids })
    for (const id of ids) {
      groupIds.delete(id)
      expanded.delete(id)
    }
    ElMessage.success('已删除 ' + result.ok_count + ' 个任务组、' + result.deleted_tasks + ' 条任务')
    scheduleSocketRefresh()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || '未确认删除结果，请刷新核对')
    scheduleSocketRefresh()
  } finally {
    deletingGroups.value = false
  }
}

// 组号是稳定标识，改名只影响所选轮次，避免同名计划被一起修改。
async function renameWorkflow(row) {
  try {
    const { value } = await ElMessageBox.prompt('已运行的定时工作流只修改本轮名称', '工作流改名', {
      inputValue: row.workflow_name,
      inputValidator: text => !!text?.trim() && text.trim().length <= 255 || '请输入 1 至 255 个字符',
    })
    await batchDispatch({ action: 'rename', workflow_id: row.workflow_id, workflow_name: value.trim() })
    scheduleSocketRefresh()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(error?.response?.data?.detail || '改名失败')
  }
}

async function groupAction(row, action) {
  try {
    const prompt = action === 'resume' ? '仅重试失败步骤？' + publishWarning(row.failed)
      : row.schedule_type === 'cron' && !row.historical ? '取消本轮及后续定时计划？' : '取消本组所有未完成步骤？'
    await ElMessageBox.confirm(prompt, row.workflow_name)
    const result = await batchDispatch({ action, workflow_id: row.workflow_id })
    ElMessage.success('已处理 ' + result.ok_count + ' 个步骤')
    scheduleSocketRefresh()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(error?.response?.data?.detail || '操作失败')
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
    const warning = ['resume', 'run_now'].includes(action) ? publishWarning(selected.value) : ''
    await ElMessageBox.confirm(
      `对 ${ids.length} 条任务执行「${labels[action] || action}」？${warning}`,
      '批量操作',
      { type: action === 'delete' ? 'warning' : 'info' },
    )
    const res = await batchDispatch({ action, task_ids: ids })
    // 表格按行对象维护勾选。仅取消服务端确认成功的项，保留失败项和请求期间新选的任务。
    const succeeded = new Set(res.ok_ids || [])
    for (const row of [...selected.value]) {
      if (!succeeded.has(row.task_id)) continue
      if (grouped.value) selectStep(row, false)
      else taskTable.value?.toggleRowSelection(row, false)
    }
    ElMessage.success(`完成：成功 ${res.ok_count}，失败 ${res.fail_count}`)
    scheduleSocketRefresh()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '批量失败')
  }
}

onMounted(() => {
  pageVisible = true
  // 飞书触发的任务可能几秒就结束，即使本页没有排队记录也需要补查漏掉的推送。
  queueTimer = setInterval(() => {
    if (pageVisible && !document.hidden) scheduleSocketRefresh()
  }, 30000)
  taskLogTimer = setInterval(() => {
    if (pageVisible) void readTaskLog({ quiet: true })
  }, 3000)
})

onActivated(() => {
  pageVisible = true
  // KeepAlive 首次挂载也会触发激活，统一在这里读取路由，避免总览跳转查询两次。
  if (hasPerm('app:read')) void ensureApps()
  deviceDirectory.value = null
  void enterPage(route.query)
})

watch(
  () => (route.name === 'dispatch' ? route.fullPath : null),
  (path, previous) => {
    // 仅处理同页改变筛选参数，例如浏览器前进或后退。
    if (path && previous) void enterPage(route.query)
  },
)

// 查询或翻页后从第一行开始看，静默刷新不会改变用户的滚动位置。
watch(loading, busy => {
  if (!busy && !listError.value) taskTable.value?.setScrollTop(0)
}, { flush: 'post' })

onDeactivated(() => {
  pageVisible = false
  leavePage()
})

onUnmounted(() => {
  clearInterval(queueTimer)
  clearInterval(taskLogTimer)
  leavePage()
})
</script>

<style scoped>
.detail-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-bottom: 12px; }
.queue-help { cursor: help; }
.queue-detail { max-height: 320px; overflow: auto; overflow-wrap: anywhere; }
.queue-device { padding: 6px 0; border-top: 1px solid var(--el-border-color-lighter); }
.workflow { display: flex; gap: 14px; align-items: center; flex-wrap: wrap; }
.workflow code { color: #64748b; }
.task-pagination {
  display: flex;
  flex: none;
  overflow-x: auto;
  white-space: nowrap;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
}
.task-pagination > span { margin-left: auto; }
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
.task-status[data-status="重启中"],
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
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) repeat(4, minmax(0, 1fr)) auto;
  gap: 10px 16px;
  margin-bottom: 12px;
}
.toolbar :deep(.el-form-item) {
  margin: 0;
  min-width: 0;
}
.toolbar :deep(.el-form-item__content) {
  min-width: 0;
}
.toolbar :deep(.el-button + .el-button) {
  margin-left: 8px;
}
.batch-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 14px;
  overflow-x: auto;
  white-space: nowrap;
}
.toolbar, .batch-bar { flex: none; }
.batch-bar :deep(.el-button + .el-button) { margin-left: 0; }
@media (max-width: 1260px) {
  .toolbar { grid-template-columns: minmax(0, 1.4fr) repeat(4, minmax(0, 1fr)); }
  .query-actions { grid-column: 1 / -1; }
}
@media (max-width: 940px) {
  .toolbar { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .task-pagination :deep(.el-pagination__jump) { display: none; }
}
@media (max-width: 620px) {
  .toolbar { gap: 8px; }
  .toolbar :deep(.el-form-item__label) { display: none; }
  .toolbar :deep(.el-button) { padding-inline: 8px; }
  .task-pagination > span { display: none; }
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
