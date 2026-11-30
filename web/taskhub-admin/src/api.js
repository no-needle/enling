import axios from 'axios'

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
  if (token) headers['X-Auth-Token'] = token
  return axios.create({
    baseURL: baseURL || '',
    headers,
    timeout: 30000,
  })
}

export async function fetchStats() {
  const { data } = await client().get('/api/admin/stats')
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

export async function listDispatch(params = {}) {
  const { data } = await client().get('/api/admin/dispatch-tasks', { params })
  return data.items || []
}

export async function createDispatch(body) {
  const { data } = await client().post('/api/admin/dispatch-tasks', body)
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
  return data.items || []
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
