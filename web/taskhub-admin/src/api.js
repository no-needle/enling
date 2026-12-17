import axios from 'axios'
import { clearSession, getJwt, setSession } from './auth'

const KEY_BASE = 'taskhub_api_base'
const KEY_TOKEN = 'taskhub_token'

export function getConfig() {
  return {
    baseURL: localStorage.getItem(KEY_BASE) || '',
    token: localStorage.getItem(KEY_TOKEN) || '',
  }
}

export function saveConfig({ baseURL, token }) {
  localStorage.setItem(KEY_BASE, baseURL ?? '')
  localStorage.setItem(KEY_TOKEN, token ?? '')
}

function client() {
  const { baseURL, token } = getConfig()
  const headers = {}
  const jwt = getJwt()
  if (jwt) headers.Authorization = `Bearer ${jwt}`
  else if (token) headers['X-Auth-Token'] = token
  const c = axios.create({
    baseURL: baseURL || '',
    headers,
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

/** 任务状态 WebSocket；token 优先 JWT */
export function connectTaskSocket(onEvent) {
  const { baseURL } = getConfig()
  const jwt = getJwt()
  const gateway = getConfig().token
  const token = jwt || gateway || ''
  let wsBase = baseURL
  if (!wsBase) {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    wsBase = `${proto}//${location.host}`
  } else {
    wsBase = wsBase.replace(/^http/, 'ws')
  }
  const url = `${wsBase.replace(/\/$/, '')}/api/ws?token=${encodeURIComponent(token)}`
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
