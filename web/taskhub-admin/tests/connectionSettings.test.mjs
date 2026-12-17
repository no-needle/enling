/** 在内存中挂载后台根组件，验证首次打开、切换网关以及 HTTP 和实时推送使用的实际地址。 */
import test from 'node:test' // 每个用例独立还原浏览器环境，避免本地配置串到其他用例。
import assert from 'node:assert/strict' // 核对地址、令牌和登录状态，不能只检查提示语。
import { readFileSync } from 'node:fs' // 读取真实的 Vue 单文件组件。
import { registerHooks } from 'node:module' // 只替换路由和消息框，不需要启动浏览器。
import { compileScript, parse } from 'vue/compiler-sfc' // 编译根组件并直接调用 setup。
import axios from 'axios' // 拦截 HTTP 请求，不接触实际的管理后台。

const source = new URL('../src/App.vue', import.meta.url)
const script = compileScript(parse(readFileSync(source, 'utf8')).descriptor, { id: 'connection-test' })
const hooks = registerHooks({
  resolve(name, context, next) {
    if (!context.parentURL?.startsWith(new URL('../src/', import.meta.url).href)) return next(name, context)
    const stubs = {
      'vue-router': 'export const useRoute=()=>({path:"/"}), useRouter=()=>({})',
      'element-plus': 'export const ElMessage={warning(){},error(){},success(){}}',
    }
    if (name in stubs) return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent(stubs[name]) }
    return next(name.startsWith('.') && !name.endsWith('.js') ? name + '.js' : name, context)
  },
  load(url, context, next) {
    if (url === source.href) return { shortCircuit: true, format: 'module', source: script.content }
    return next(url, context)
  },
})
const { default: app } = await import(source.href)
const api = await import('../src/api.js')
hooks.deregister()

function browser(t, base = '', token = '', jwt = 'test-session') {
  const values = new Map([['taskhub_api_base', base], ['taskhub_token', token], ['taskhub_jwt', jwt]])
  const store = {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  }
  const location = Object.assign(new URL('https://console.example/'), { reload: t.mock.fn() })
  const globals = { localStorage: store, sessionStorage: store, location, window: { location } }
  for (const [key, value] of Object.entries(globals)) {
    const old = Object.getOwnPropertyDescriptor(globalThis, key)
    Object.defineProperty(globalThis, key, { configurable: true, value })
    t.after(() => old ? Object.defineProperty(globalThis, key, old) : delete globalThis[key])
  }
  return app.setup({}, { expose() {} })
}

test('误存的登录名和密码在首次加载前一并清理，保留原登录并恢复统计和推送地址', async t => {
  browser(t, 'admin', 'wrong-value')
  assert.deepEqual(api.getConfig(), { baseURL: '', token: '' })
  const adapter = axios.defaults.adapter
  t.after(() => { axios.defaults.adapter = adapter })
  axios.defaults.adapter = async config => {
    assert.equal(axios.getUri(config), '/api/admin/stats')
    assert.equal(config.headers.Authorization, 'Bearer test-session')
    return { data: { dispatch: {} } }
  }
  await api.fetchStats()
  const original = globalThis.WebSocket
  t.after(() => { globalThis.WebSocket = original })
  globalThis.WebSocket = class {
    constructor(url) { this.url = url }
    addEventListener(event, fn) { if (event === 'close') fn() }
  }
  assert.equal(api.connectTaskSocket(() => {}).url, 'wss://console.example/api/ws?token=test-session')
})

test('不能保存登录名、相对地址、带凭据或多余路径的地址，合法旧配置不受影响', t => {
  const vm = browser(t, 'https://gateway.example:8088', 'valid-key')
  vm.openSettings()
  for (const bad of ['admin', '/admin', '//wrong.example', 'https://', 'https://user@host',
    'https://host/admin', 'https://host/api', 'https://host?x=1', 'https://host#abc',
    'https://host\\admin', 'ws://host', 'http://insecure.example']) {
    vm.baseURL.value = bad
    vm.save()
    assert.equal(vm.settingsOpen.value, true, bad)
    assert.deepEqual(api.getConfig(), { baseURL: 'https://gateway.example:8088', token: 'valid-key' }, bad)
  }
  assert.equal(location.reload.mock.callCount(), 0)
})

test('无登录会话时清理旧密码，登录请求不携带误存的网关令牌', async t => {
  browser(t, 'admin', 'wrong-value', '')
  const adapter = axios.defaults.adapter
  t.after(() => { axios.defaults.adapter = adapter })
  axios.defaults.adapter = async config => {
    assert.equal(config.method, 'post')
    assert.equal(axios.getUri(config), '/api/auth/login')
    assert.equal(config.headers['X-Auth-Token'], undefined)
    assert.equal(config.headers.Authorization, undefined)
    return { data: { access_token: 'signed-in', user: {} } }
  }
  await api.login('demo', 'example')
  assert.equal(localStorage.getItem('taskhub_jwt'), 'signed-in')
})

test('只使用网关令牌的旧配置仍然可用，未改配置不重连，切换站点不携带原凭据', t => {
  const vm = browser(t, '', 'valid-key', '')
  vm.openSettings()
  assert.equal(vm.token.value, '')
  vm.save()
  assert.equal(api.getConfig().token, 'valid-key')
  assert.equal(location.reload.mock.callCount(), 0)
  localStorage.setItem('taskhub_jwt', 'test-session')
  vm.openSettings()
  vm.baseURL.value = ' https://other.example:8088/ '
  vm.save()
  assert.equal(vm.settingsOpen.value, true)
  assert.deepEqual(api.getConfig(), { baseURL: '', token: 'valid-key' })
  vm.useToken.value = false
  vm.save()
  assert.deepEqual(api.getConfig(), { baseURL: 'https://other.example:8088', token: '' })
  assert.equal(localStorage.getItem('taskhub_jwt'), null)
  assert.equal(location.reload.mock.callCount(), 1)
})

test('恢复默认设置只改草稿，确认后清掉旧站点凭据和任务快照', t => {
  const vm = browser(t, 'https://gateway.example/', 'valid-key')
  sessionStorage.setItem('taskhub_dispatch_list_snapshot', 'old')
  vm.openSettings()
  vm.restoreDefaults()
  assert.equal(api.getConfig().token, 'valid-key')
  vm.save()
  assert.deepEqual(api.getConfig(), { baseURL: '', token: '' })
  assert.equal(localStorage.getItem('taskhub_jwt'), null)
  assert.equal(sessionStorage.getItem('taskhub_dispatch_list_snapshot'), null)
  assert.equal(location.reload.mock.callCount(), 1)
})
