/**
 * 任务列表后台缓存。
 *
 * 离开任务页后保留列表与 WebSocket，推送能直接更新的字段仍写入缓存。
 * 参数摘要无法确认的新命中和断线期间的变化，等用户返回后合并补查。
 */
import { computed, reactive, ref } from 'vue' // Vue 的响应式状态让表格只更新变化的行。
import { connectTaskSocket, fetchDispatch, listApps, listDispatch } from '../api'

const SNAPSHOT_KEY = 'taskhub_dispatch_list_snapshot'
const PAGE_SIZES = [20, 50, 100, 200]
const DEFAULT_PAGE_SIZE = 50
export const pageSizes = PAGE_SIZES

const multiKeys = ['job', 'device_id', 'status']

// 旧缓存和路由单选值是字符串。每次查询都复制成独立数组，避免编辑表单影响已发出的请求。
function normalizeFilter(query = {}) {
  const result = { workflow: String(query.workflow || '').trim(), q: String(query.q || '').trim() }
  for (const key of multiKeys) {
    const values = Array.isArray(query[key]) ? query[key] : [query[key]]
    result[key] = [...new Set(values.map(value => String(value || '').trim()).filter(Boolean))]
  }
  return result
}

function readSnapshot() {
  try {
    const raw = sessionStorage.getItem(SNAPSHOT_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || !Array.isArray(parsed.items)) return null
    return parsed
  } catch {
    return null
  }
}

// 组列表包含同一周期任务的多轮记录，不能复用按 task_id 去重的普通列表快照。
export const grouped = ref(true)
const cached = readSnapshot()
const snapshot = cached?.grouped === grouped.value ? cached : null
const snapshotFilter = snapshot?.filter || {}

export const rows = ref(snapshot?.items || [])
export const loading = ref(false)
export const listError = ref('')
export const syncError = ref('')
export const page = ref(Number(snapshot?.page) > 0 ? Number(snapshot.page) : 1)
export const total = ref(snapshot?.total ?? 0)
export const pageSize = ref(PAGE_SIZES.includes(snapshot?.page_size) ? snapshot.page_size : DEFAULT_PAGE_SIZE)
export const listLoaded = ref(Number.isInteger(snapshot?.total))
export const wsOk = ref(false)
export const allApps = ref([])
export const filter = reactive(normalizeFilter(snapshotFilter))
export const appliedFilter = reactive(normalizeFilter(snapshotFilter))

const activePage = ref(false)
let loadSequence = 0
// 请求占用与可见遮罩分开，后台补查仍需防止重复请求，但不阻断表格操作。
let fetching = false
// 仅记录当前后台请求发出后移除的任务，频繁推送时其他行仍能正常补齐。
let removedDuringRefresh = null
let createdDuringRefresh = null
let retryDelay = 0
let openedSocket = false
let ws = null
let wsRetryTimer = null
let wsRefreshTimer = null
let wsRefreshPending = false
let appsLoading = null
let started = false
let linkedFilter = null

function filterActive(query = appliedFilter) {
  return Boolean(query.q || query.workflow) || multiKeys.some(key => query[key].length > 0)
}

function sameFilter(a, b) {
  return a.workflow === b.workflow && a.q === b.q && multiKeys.every(key =>
    a[key].length === b[key].length && a[key].every(value => b[key].includes(value)))
}

function slimRow(row) {
  return {
    task_id: row.task_id,
    workflow_id: row.workflow_id,
    workflow_name: row.workflow_name,
    upstream_task_id: row.upstream_task_id,
    historical: row.historical,
    shop_key: row.shop_key,
    status: row.status,
    job: row.job,
    device_id: row.device_id || '',
    executed_device_id: row.executed_device_id || '',
    // 缓存只保留输出入口，商品明细始终由当前账号按权限获取。
    output_summary: row.output_summary || null,
    output_run_id: row.output_run_id || null,
    device_ids: Array.isArray(row.device_ids) ? row.device_ids : [],
    priority: row.priority,
    schedule_type: row.schedule_type,
    schedule_expr: row.schedule_expr || '',
    next_run_at: row.next_run_at || null,
    created_at: row.created_at || null,
    updated_at: row.updated_at || null,
    error: row.error ? String(row.error).slice(0, 180) : '',
    payload: row.payload && typeof row.payload === 'object'
      ? {
          // 刷新页面只恢复依赖序号，不把步骤业务参数持久化到浏览器。
          _dag: row.payload._dag ? {number:row.payload._dag.number, after:row.payload._dag.after} : undefined,
          upstream_task_id: row.payload.upstream_task_id,
          downstream_task_id: row.payload.downstream_task_id,
        }
      : {},
  }
}

function writeSnapshot() {
  try {
    sessionStorage.setItem(
      SNAPSHOT_KEY,
      JSON.stringify({
        grouped: grouped.value,
        saved_at: Date.now(),
        page: page.value,
        total: total.value,
        page_size: pageSize.value,
        filter: { ...appliedFilter },
        items: rows.value.map(slimRow),
      }),
    )
  } catch {
    /* 隐私模式或配额满时忽略快照 */
  }
}

function rowMatchesFilter(row, query = appliedFilter) {
  // 同一条件任选其一即可，不同条件须同时满足。候选设备和最后实际执行设备均可命中。
  if (query.job.length && !query.job.includes(row.job)) return false
  if (query.status.length && !query.status.includes(row.status)) return false
  if (query.device_id.length && !query.device_id.some(id => row.device_id === id
    || row.executed_device_id === id || row.device_ids?.includes(id))) return false
  return true
}

function patchRow(row, incoming) {
  // 列表接口会重新生成设备数组和参数摘要。内容相同时保留引用，避免整行重新布局。
  for (const [key, value] of Object.entries(incoming)) {
    if (row[key] === value) continue
    if (value && typeof value === 'object' && JSON.stringify(row[key]) === JSON.stringify(value)) continue
    row[key] = value
  }
  return row
}

// 网关时间统一为 UTC 六位小数。保留微秒，避免同一毫秒内的入队响应覆盖领取推送。
function isOlder(incoming, current) {
  return !!current?.updated_at && !!incoming?.updated_at && incoming.updated_at < current.updated_at
}

function mergeIncomingRows(incoming, keepRows) {
  // 后台请求可能早于实时消息发出，不能把已执行的任务覆盖回排队中。
  const localById = new Map(rows.value.map((row) => [row.task_id, row]))
  return (incoming || []).map((item) => {
    const local = localById.get(item.task_id)
    if (!local) return item
    if (isOlder(item, local)) return keepRows ? local : { ...item, ...local }
    return keepRows ? patchRow(local, item) : item
  })
}

export function scheduleSocketRefresh() {
  // 页面停用时只保留一次补查标记。即使收到大量推送，也无需让网关重复扫描完整参数。
  wsRefreshPending = true
  if (!activePage.value || wsRefreshTimer || fetching) return
  // 断线或筛选页可能产生空位时，合并补查当前页。
  wsRefreshTimer = setTimeout(() => {
    wsRefreshTimer = null
    if (!activePage.value || fetching) return
    wsRefreshPending = false
    void loadPage(page.value, { ...appliedFilter }, { quiet: true })
  }, retryDelay || 250)
}

function refreshTaskError(task) {
  // 失败通知只读这一行，避免普通状态变化拉取整页。
  void fetchDispatch(task.task_id).then((detail) => {
    const idx = rows.value.findIndex((row) => row.task_id === task.task_id)
    if (idx < 0 || rows.value[idx].updated_at !== detail.updated_at) return
    rows.value[idx].error = detail.error
    writeSnapshot()
  }).catch(() => {
    // 错误正文也可在重连补查时恢复。
  })
}

export function applyWsEvent(msg) {
  if (!msg || !msg.type) return
  if (msg.type === 'hello') {
    wsOk.value = true
    return
  }
  // 一个分支变更会影响整组进度、排序和分页，合并推送后静默补查。
  if ((grouped.value || appliedFilter.workflow) && msg.type.startsWith('task_')) return scheduleSocketRefresh()
  if (msg.type === 'task_resync' || msg.type === 'task_batch') {
    scheduleSocketRefresh()
    return
  }
  if (msg.type === 'task_deleted') {
    const tid = msg.task_id || msg.task?.task_id
    if (!tid) return
    removedDuringRefresh?.add(tid)
    const index = rows.value.findIndex((row) => row.task_id === tid)
    if (index >= 0) rows.value.splice(index, 1)
    // 删除通知只有任务 ID，需要由服务端核对筛选后的总数和补齐当前页。
    scheduleSocketRefresh()
    writeSnapshot()
    return
  }
  if (msg.type !== 'task_updated' && msg.type !== 'task_created') return
  const task = msg.task
  if (!task?.task_id) return
  const idx = rows.value.findIndex((row) => row.task_id === task.task_id)
  const previous = rows.value[idx]
  // 接口与实时推送可能乱序到达，在筛选和写缓存之前拦截过期状态。
  if (isOlder(task, previous)) return
  // 任务创建后应用不变，可在触发关键词补查前排除其他应用。手动切换筛选时，
  // 已生效的条件仍属于旧页面，不能据此忽略即将返回的新结果中的变化。
  if (!previous && !loading.value && task.job && appliedFilter.job.length && !appliedFilter.job.includes(task.job)) return
  const needsError = msg.partial && task.has_error && (idx >= 0 || msg.type === 'task_created')
    && (!previous?.error || task.updated_at !== previous.updated_at)
  const updated = { ...previous, ...task }
  if (msg.partial) {
    updated.payload = { ...previous?.payload, ...task.payload }
    if (!task.has_error) updated.error = ''
  }
  // 推送和缓存只有参数摘要。保留已命中的行并更新状态，新行等服务端确认后再展示。
  if (appliedFilter.q) {
    scheduleSocketRefresh()
    if (idx < 0) return
  }
  if (!rowMatchesFilter(updated)) {
    removedDuringRefresh?.add(task.task_id)
    if (idx >= 0) {
      rows.value.splice(idx, 1)
      writeSnapshot()
    }
    // 其他页的任务也可能移出状态或关键词筛选，合并刷新服务端总数。
    if (idx >= 0 || appliedFilter.status.length || appliedFilter.device_id.length) scheduleSocketRefresh()
    return
  }
  removedDuringRefresh?.delete(task.task_id)
  if (idx >= 0) {
    patchRow(previous, updated)
  } else if (page.value === 1 && msg.type === 'task_created') {
    createdDuringRefresh?.add(updated.task_id)
    rows.value.unshift(updated)
    if (rows.value.length > pageSize.value) {
      rows.value.pop()
    }
    scheduleSocketRefresh()
  } else if (msg.type === 'task_created' || appliedFilter.status.length || appliedFilter.device_id.length) {
    // 新任务和筛选范围变化会影响其他页，需要合并补查总数。
    scheduleSocketRefresh()
  }
  if (needsError) {
    // 列表离开后也不逐条请求错误详情，回到页面时一次补全。
    if (activePage.value) refreshTaskError(task)
    else scheduleSocketRefresh()
  }
  writeSnapshot()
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

function startWs() {
  stopWs()
  try {
    ws = connectTaskSocket((msg) => applyWsEvent(msg))
    ws.onopen = () => {
      wsOk.value = true
      // 首次连接也可能正在显示上次会话的快照，补查连接建立之前已完成的外部任务。
      if (openedSocket || listLoaded.value) scheduleSocketRefresh()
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

export async function ensureApps() {
  if (allApps.value.length) return allApps.value
  if (appsLoading) return appsLoading
  appsLoading = listApps()
    .then((items) => {
      allApps.value = items || []
      return allApps.value
    })
    .catch(() => {
      allApps.value = []
      return allApps.value
    })
    .finally(() => {
      appsLoading = null
    })
  return appsLoading
}

export async function loadPage(targetPage, query = { ...appliedFilter }, options = {}) {
  const { quiet = false, size = pageSize.value } = options
  query = normalizeFilter(query)
  const sequence = ++loadSequence
  fetching = true
  removedDuringRefresh = new Set()
  createdDuringRefresh = new Set()
  if (!quiet) {
    // 手动查询优先，旧筛选的补查和退避计时不应再覆盖用户的选择。
    clearTimeout(wsRefreshTimer)
    wsRefreshTimer = null
    wsRefreshPending = false
    retryDelay = 0
    syncError.value = ''
  }
  loading.value = !quiet
  if (!quiet) listError.value = ''
  try {
    // FastAPI 接收重复的同名参数。URLSearchParams 可避开 Axios 默认的 job[] 数组写法。
    const params = new URLSearchParams({ limit: size, offset: (targetPage - 1) * size })
    if (grouped.value) params.set('grouped', 'true')
    if (query.workflow) params.set('workflow', query.workflow)
    if (query.q) params.set('q', query.q)
    for (const key of multiKeys) {
      for (const value of query[key]) params.append(key, value)
    }
    const data = await listDispatch(params)
    if (sequence !== loadSequence) return null
    if (!Number.isInteger(data.total) || data.total < 0) {
      throw new Error('任务接口未返回分页总数，请同步更新恩零 Server')
    }
    const lastPage = Math.max(1, Math.ceil(data.total / size))
    if (targetPage > lastPage) {
      return await loadPage(lastPage, query, options)
    }
    const samePage = targetPage === page.value && size === pageSize.value && sameFilter(query, appliedFilter)
    const keepRows = quiet && samePage
    Object.assign(appliedFilter, query)
    page.value = targetPage
    // 同一计划的 task_id 可跨组重复。用组合键复用行对象，保留静默刷新期间的勾选。
    const groupKey = row => [row.workflow_id, row.task_id].join('/')
    const existing = grouped.value && keepRows ? new Map(rows.value.map(row => [groupKey(row), row])) : null
    let next = grouped.value ? data.items.map(item => {
      const local = existing?.get(groupKey(item))
      return local ? patchRow(local, item) : item
    }) : mergeIncomingRows((data.items || []).filter(item => !samePage || !removedDuringRefresh?.has(item.task_id)), keepRows)
    // 请求发出后实时插入的新任务可能不在旧响应里。仅保留仍可见且响应缺失的行，后续补查校准总数。
    if (samePage && createdDuringRefresh?.size) {
      const returned = new Set(next.map(row => row.task_id))
      const fresh = rows.value.filter(row => createdDuringRefresh.has(row.task_id) && !returned.has(row.task_id))
      next = [...fresh, ...next].slice(0, size)
    }
    // Element Plus 换数组会清空选择。仅在成员或顺序改变时原地调整，移出当前页的任务自动取消勾选。
    if (!keepRows) rows.value = next
    else if (next.length !== rows.value.length || next.some((item, i) => item !== rows.value[i])) {
      rows.value.splice(0, rows.value.length, ...next)
    }
    total.value = grouped.value ? data.total : Math.max(data.total, next.length)
    syncError.value = ''
    retryDelay = 0
    pageSize.value = size
    listLoaded.value = true
    listError.value = ''
    writeSnapshot()
    return data
  } catch (error) {
    if (sequence !== loadSequence) return null
    const detail = error?.response?.data?.detail
    const status = error?.response?.status
    const reason = typeof detail === 'string' ? detail : error.message
    const message = [status ? `任务列表请求失败（HTTP ${status}）` : '任务列表请求失败', reason]
      .filter(Boolean)
      .join(' · ')
    if (quiet && listLoaded.value) {
      // 后台失败保留表格和勾选，用原状态位提示，复用推送定时器避免叠加请求。
      syncError.value = message
      retryDelay = Math.min(30000, retryDelay ? retryDelay * 2 : 1000)
      wsRefreshPending = true
    } else listError.value = message
    return null
  } finally {
    if (sequence === loadSequence) {
      fetching = false
      removedDuringRefresh = null
      createdDuringRefresh = null
      loading.value = false
    }
    if (wsRefreshPending) scheduleSocketRefresh()
  }
}

export function load(query = { ...filter }) {
  return loadPage(1, { ...query })
}

export function resetFilters() {
  Object.assign(filter, normalizeFilter())
  return load()
}

/**
 * 把写接口返回的任务写回列表。
 * 必须按 task_id 合并，不能要求「点击时的 row 对象」仍是 rows 里的同一引用：
 * server 重启后 WS 重连会 quiet 刷新列表，旧引用失效会导致状态停在「失败」。
 */
export function applyTaskResponse(_previousRow, task) {
  if (!task?.task_id) return
  applyWsEvent({ type: 'task_updated', task })
}

/** 总览链接独立查询，普通菜单切换复用已确认的筛选和页码。 */
export async function enterPage(routeQuery = {}) {
  activePage.value = true
  ensureStarted()
  const query = typeof routeQuery === 'string' ? { status: routeQuery } : routeQuery || {}
  const incoming = normalizeFilter(query)
  if (query.from === 'overview' || filterActive(incoming)) {
    linkedFilter = incoming
    Object.assign(filter, normalizeFilter(incoming))
    return load()
  }
  // 仅清除上次从总览带入的条件，用户后来自己改过的多选条件应保留。
  const clearLink = linkedFilter && filterActive(linkedFilter) && sameFilter(filter, linkedFilter)
  linkedFilter = null
  if (clearLink) return resetFilters()
  if (!loading.value && (!listLoaded.value || listError.value || (!rows.value.length && !filterActive(appliedFilter)))) {
    return loadPage(page.value, appliedFilter)
  }
  if (wsRefreshPending && !fetching && !wsRefreshTimer) {
    wsRefreshPending = false
    return loadPage(page.value, appliedFilter, { quiet: true })
  }
}

export function leavePage() {
  activePage.value = false
  // 清除离开前已排定的补查与失败重试。保留连接和待更新标记，返回时沿用原页码。
  clearTimeout(wsRefreshTimer)
  wsRefreshTimer = null
}

export function ensureStarted() {
  if (started) return
  started = true
  startWs()
}

export const hasActiveFilter = computed(() => filterActive(appliedFilter))

export function filtersEqual(a, b) {
  return sameFilter(normalizeFilter(a), normalizeFilter(b))
}
