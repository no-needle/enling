// 浏览器只访问当前网站的 /api，由开发代理或生产 Nginx 转发到同一台恩零 Server。
import axios from 'axios' // 每次请求读取当前账号的登录凭据，统一处理超时和登录失效。
import { clearSession, getJwt, setSession } from './auth'

// 安装包使用原始二进制上传，后台只向管理员开放发布与分发。
export async function pluginRequest(path, body) {
  const url = (path.startsWith('/forms/') ? '/api/plugins/market' : '/api/admin/plugins') + path
  const response = body === undefined ? await client().get(url) : await client().post(url, body,
    body instanceof Blob ? {headers: {'Content-Type':'application/octet-stream'}} : {})
  return response.data
}

function client() {
  const jwt = getJwt()
  const c = axios.create({
    headers: jwt ? { Authorization: `Bearer ${jwt}` } : {},
    timeout: 30000,
  })
  c.interceptors.response.use(
    (res) => res,
    (err) => {
      const status = err?.response?.status
      if (status === 401 && !window.location.pathname.startsWith('/login')) {
        clearSession()
        window.location.assign('/login')
      }
      return Promise.reject(err)
    },
  )
  return c
}

export async function login(username, password) {
  const { data } = await client().post('/api/auth/login', { username, password })
  setSession({ access_token: data.access_token, user: data.user })
  return data
}

export function logout() {
  clearSession()
}

export async function fetchMe() {
  const { data } = await client().get('/api/auth/me')
  return data.user
}

export async function listIamPermissions() {
  const { data } = await client().get('/api/admin/iam/permissions')
  return data.items || []
}

export async function listIamRoles() {
  const { data } = await client().get('/api/admin/iam/roles')
  return data.items || []
}

export async function updateIamRole(roleKey, permissions) {
  const { data } = await client().put(`/api/admin/iam/roles/${encodeURIComponent(roleKey)}`, {
    permissions,
  })
  return data
}

export async function listIamUsers() {
  const { data } = await client().get('/api/admin/iam/users')
  return data.items || []
}

export async function createIamUser(body) {
  const { data } = await client().post('/api/admin/iam/users', body)
  return data
}

export async function updateIamUser(userId, body) {
  const { data } = await client().put(`/api/admin/iam/users/${userId}`, body)
  return data
}

export async function deleteIamUser(userId) {
  const { data } = await client().delete(`/api/admin/iam/users/${userId}`)
  return data
}

/** 推送与页面共用主机和端口，HTTPS 页面必须使用加密的 WebSocket 连接。 */
export function connectTaskSocket(onEvent) {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
  const url = `${proto}//${location.host}/api/ws?token=${encodeURIComponent(getJwt())}`
  const ws = new WebSocket(url)
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data)
      onEvent && onEvent(msg)
    } catch {
      /* ignore */
    }
  }
  const ping = setInterval(() => {
    if (ws.readyState === WebSocket.OPEN) ws.send('ping')
  }, 25000)
  ws.addEventListener('close', () => clearInterval(ping))
  return ws
}

// 通过管理端已有的鉴权客户端读取服务器采样，保持与总览一致的登录和权限处理。
export async function fetchServerMemory() {
  const { data } = await client().get('/api/admin/server-memory')
  return data
}

export async function fetchStats() {
  const { data } = await client().get('/api/admin/stats')
  return data
}

export async function importProductTasks(body) {
  const { data } = await client().post('/api/admin/product-tasks/import', body)
  return data
}

export async function copyLegacyProductTasks(body) {
  const { data } = await client().post('/api/admin/product-tasks/copy-legacy', body)
  return data
}

export async function listJobs() {
  const { data } = await client().get('/api/admin/jobs')
  return data.items || []
}

// 只发送明确选中的店铺编号，避免编辑应用默认参数时覆盖其他设备刚上报的降级。
export async function publishModes(job, change = null) {
  const path = '/api/admin/settings/publish-modes/' + encodeURIComponent(job)
  const { data } = change ? await client().put(path, change) : await client().get(path)
  if (data.enabled === false) throw new Error("应用降级已关闭，请刷新应用列表")
  return data.items
}

export async function listApps(params = {}) {
  const { data } = await client().get('/api/admin/apps', { params })
  return data.items || []
}

export async function createApp(body) {
  const { data } = await client().post('/api/admin/apps', body)
  return data
}

export async function updateApp(jobName, body) {
  const { data } = await client().put(
    `/api/admin/apps/${encodeURIComponent(jobName)}`,
    body,
  )
  return data
}

export async function deleteApp(jobName) {
  const { data } = await client().delete(
    `/api/admin/apps/${encodeURIComponent(jobName)}`,
  )
  return data
}

export async function managedUpdate(action, body) {
  const url = '/api/admin/managed-update'
  const response = action === 'status'
    ? await client().get(url)
    : await client().post(action === 'start' ? url : `${url}/${action}`, body)
  return response.data
}

export async function listDispatch(params = {}) {
  const { data } = await client().get('/api/admin/dispatch-tasks', { params })
  if (!Array.isArray(data?.items)) {
    throw new Error('任务接口未返回列表，请检查管理端 API 地址与反向代理配置')
  }
  return data
}

// 整组一次提交，避免前端逐步创建时部分成功、部分失败。
export async function createWorkflow(body) {
  const { data } = await client().post('/api/admin/dispatch/workflows', body)
  return data
}

export async function createDispatch(body) {
  const { data } = await client().post('/api/admin/dispatch-tasks', body)
  return data
}

// 实时通知只带列表字段，打开详情时用同一权限按任务 ID 读取。
export async function fetchDispatch(taskId) {
  const { data } = await client().get(`/api/admin/dispatch-tasks/${encodeURIComponent(taskId)}`)
  return data
}

// 仅在用户查看排队原因时请求设备占用信息，不随每行列表一起加载。
export async function fetchQueueInfo(taskId) {
  const { data } = await client().get(`/api/admin/dispatch-tasks/${encodeURIComponent(taskId)}/queue-info`)
  return data
}

// 按执行批次精确读取，避免轮询改变当前查看的结果。
export async function fetchRunOutput(taskId, runId) {
  const { data } = await client().get(`/api/admin/dispatch-tasks/${encodeURIComponent(taskId)}/runs/${encodeURIComponent(runId)}/output`)
  return data
}

export async function fetchDispatchRuns(taskId, params) {
  const { data } = await client().get(`/api/admin/dispatch-tasks/${encodeURIComponent(taskId)}/runs`, { params })
  return data
}

export async function fetchDispatchLog(taskId, params) {
  const { data } = await client().get(`/api/admin/dispatch-tasks/${encodeURIComponent(taskId)}/logs`, { params })
  return data
}

export async function updateDispatchPayload(taskId, body) {
  const { data } = await client().put(`/api/admin/dispatch-tasks/${encodeURIComponent(taskId)}/payload`, body)
  return data
}

export async function cancelDispatch(taskId) {
  const { data } = await client().post(`/api/admin/dispatch-tasks/${taskId}/cancel`)
  return data
}

export async function pauseDispatch(taskId) {
  const { data } = await client().post(`/api/admin/dispatch-tasks/${taskId}/pause`)
  return data
}

export async function requeueDispatch(taskId) {
  const { data } = await client().post(`/api/admin/dispatch-tasks/${taskId}/requeue`)
  return data
}

export async function runNowDispatch(taskId) {
  const { data } = await client().post(`/api/admin/dispatch-tasks/${taskId}/run-now`)
  return data
}

export async function deleteDispatch(taskId) {
  const { data } = await client().delete(`/api/admin/dispatch-tasks/${taskId}`)
  return data
}

export async function batchDispatch(body) {
  const { data } = await client().post('/api/admin/dispatch-tasks/batch', body)
  return data
}

export async function fetchLogApps() {
  const { data } = await client().get('/api/admin/logs/apps')
  return data.items || []
}

export async function fetchLogFiles(app) {
  const { data } = await client().get('/api/admin/logs', { params: { app } })
  return data.items || []
}

export async function fetchLogContent(app, file, tail_lines = 500) {
  const { data } = await client().get('/api/admin/logs/content', {
    params: { app, file, tail_lines },
  })
  return data
}

export async function openDeviceDesktop(deviceId, { preview = false } = {}) {
  const { data } = await client().post(`/api/admin/devices/${encodeURIComponent(deviceId)}/remote-desktop`,
    undefined, { params: preview ? { preview: true } : undefined })
  return data.url
}

export async function listDevices(params = {}) {
  const { data } = await client().get('/api/admin/devices', { params })
  return data.items || []
}

export async function createDevice(body) {
  const { data } = await client().post('/api/admin/devices', body)
  return data
}

export async function updateDevice(deviceId, body) {
  const { data } = await client().put(
    `/api/admin/devices/${encodeURIComponent(deviceId)}`,
    body,
  )
  return data
}

export async function deleteDevice(deviceId) {
  const { data } = await client().delete(
    `/api/admin/devices/${encodeURIComponent(deviceId)}`,
  )
  return data
}

// 渠道先于账号组创建，队列只需读取目录，不依赖店铺账号权限。
export async function listChannels() {
  const { data } = await client().get('/api/admin/channels')
  return data.items
}

export async function createChannel(body) {
  const { data } = await client().post('/api/admin/channels', body)
  return data
}

export async function listShops(params = {}) {
  const { data } = await client().get('/api/admin/shops', { params })
  return data.items || []
}

export async function createShop(body) {
  const { data } = await client().post('/api/admin/shops', body)
  return data
}

export async function updateShop(shopKey, body) {
  const { data } = await client().put(
    `/api/admin/shops/${encodeURIComponent(shopKey)}`,
    body,
  )
  return data
}

export async function deleteShop(shopKey) {
  const { data } = await client().delete(
    `/api/admin/shops/${encodeURIComponent(shopKey)}`,
  )
  return data
}

export async function createAccount(shopKey, body) {
  const { data } = await client().post(
    `/api/admin/shops/${encodeURIComponent(shopKey)}/accounts`,
    body,
  )
  return data
}

export async function updateAccount(accountId, body) {
  const { data } = await client().put(`/api/admin/shop-accounts/${accountId}`, body)
  return data
}

export async function deleteAccount(accountId) {
  const { data } = await client().delete(`/api/admin/shop-accounts/${accountId}`)
  return data
}

export async function listProduct(params = {}) {
  const { data } = await client().get('/api/admin/product-tasks', { params })
  return data
}

export async function createProduct(body) {
  const { data } = await client().post('/api/admin/product-tasks', body)
  return data
}

export async function cancelProduct(taskId) {
  const { data } = await client().post(`/api/admin/product-tasks/${taskId}/cancel`)
  return data
}

export async function requeueProduct(taskId) {
  const { data } = await client().post(`/api/admin/product-tasks/${taskId}/requeue`)
  return data
}
