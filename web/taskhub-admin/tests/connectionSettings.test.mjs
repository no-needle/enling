/** 在内存中验证旧配置清理、登录权限和同源请求，避免向错误的站点发送登录凭据。 */
import test from 'node:test' // 每个用例独立还原浏览器环境，避免本地配置串到其他用例。
import assert from 'node:assert/strict' // 核对地址、令牌和登录状态，不能只检查提示语。
import { readFileSync } from 'node:fs' // 读取真实的 Vue 单文件组件。
import { registerHooks } from 'node:module' // 加载真实路由守卫，用内存历史和占位页面避免依赖浏览器。
import { compileScript, parse } from 'vue/compiler-sfc' // 编译根组件并直接调用 setup。
import axios from 'axios' // 拦截 HTTP 请求，不接触实际的管理后台。

const source = new URL('../src/App.vue', import.meta.url)
const script = compileScript(parse(readFileSync(source, 'utf8')).descriptor, { id: 'connection-test' })
const hooks = registerHooks({
  resolve(name, context, next) {
    if (!context.parentURL?.startsWith(new URL('../src/', import.meta.url).href)) return next(name, context)
    const stubs = {
      'vue-router': `export { createRouter, createMemoryHistory as createWebHistory } from '${import.meta.resolve('vue-router')}'
        export const useRoute=()=>({path:"/"}), useRouter=()=>({})`,
      'element-plus': 'export const ElMessage={success(){}}',
    }
    if (name.endsWith('.vue')) return { shortCircuit: true, url: 'data:text/javascript,export default {}' }
    if (name in stubs) return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent(stubs[name]) }
    return next(name.startsWith('.') && !name.endsWith('.js') ? name + '.js' : name, context)
  },
  load(url, context, next) {
    if (url === source.href) return { shortCircuit: true, format: 'module', source: script.content }
    return next(url, context)
  },
})
const { default: app } = await import(source.href)
const { default: router } = await import('../src/router.js')
const api = await import('../src/api.js')
const auth = await import('../src/auth.js')
hooks.deregister()

const session = { access_token: 'test-session', user: { username: 'demo' } }

function storage() {
  const values = new Map()
  return {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  }
}

function browser(t, base) {
  const location = Object.assign(new URL('https://console.example/'), { replace: t.mock.fn() })
  // 只记录连接地址，模拟立即断开以释放客户端的心跳定时器。
  class WebSocket {
    constructor(url) { this.url = url }
    addEventListener(event, fn) { if (event === 'close') fn() }
  }
  const globals = { localStorage: storage(), sessionStorage: storage(), location, window: { location }, WebSocket }
  for (const [key, value] of Object.entries(globals)) {
    const old = Object.getOwnPropertyDescriptor(globalThis, key)
    Object.defineProperty(globalThis, key, { configurable: true, value })
    t.after(() => old ? Object.defineProperty(globalThis, key, old) : delete globalThis[key])
  }
  localStorage.setItem('taskhub_api_base', base)
  localStorage.setItem('taskhub_token', 'old-key')
}

for (const base of ['', 'admin', 'https://console.example:443/']) {
  test(`旧地址为「${base || '空'}」时清理连接设置，保留本站登录`, t => {
    browser(t, base)
    auth.setSession(session)
    app.setup({}, { expose() {} })
    assert.equal(localStorage.getItem('taskhub_api_base'), null)
    assert.equal(localStorage.getItem('taskhub_token'), null)
    assert.equal(auth.getJwt(), session.access_token)
    assert.deepEqual(auth.getUser(), session.user)
    assert.equal(location.replace.mock.callCount(), 0)
  })
}

test('旧地址指向外站时，清除原站凭据和任务快照后回到登录页', t => {
  browser(t, 'https://old.example')
  auth.setSession(session)
  sessionStorage.setItem('taskhub_dispatch_list_snapshot', 'old')
  app.setup({}, { expose() {} })
  assert.equal(localStorage.getItem('taskhub_api_base'), null)
  assert.equal(localStorage.getItem('taskhub_token'), null)
  assert.equal(auth.getJwt(), '')
  assert.equal(auth.getUser(), null)
  assert.equal(sessionStorage.getItem('taskhub_dispatch_list_snapshot'), null)
  assert.deepEqual(location.replace.mock.calls.map(call => call.arguments), [['/login']])
})

test('即使旧配置尚未清理，登录、统计和实时推送也只使用本站地址与本站签发的 JWT', async t => {
  browser(t, 'https://old.example')
  // 故意跳过根组件初始化，验证请求本身不会从旧配置读取地址或网关令牌。
  assert.doesNotMatch(api.connectTaskSocket()?.url ?? '', /old-key/)
  const requests = []
  const adapter = axios.defaults.adapter
  t.after(() => { axios.defaults.adapter = adapter })
  axios.defaults.adapter = async config => {
    assert.equal(config.headers.has('X-Auth-Token'), false)
    requests.push([config.method, axios.getUri(config), config.headers.get('Authorization')])
    return { data: config.method === 'post' ? session : { dispatch: {} } }
  }
  await api.login('demo', 'example')
  assert.deepEqual(auth.getUser(), session.user)
  await api.fetchStats()
  assert.deepEqual(requests, [
    ['post', '/api/auth/login', undefined],
    ['get', '/api/admin/stats', 'Bearer test-session'],
  ])
  assert.equal(api.connectTaskSocket().url, 'wss://console.example/api/ws?token=test-session')
  location.href = 'http://console.example:5173/'
  assert.equal(api.connectTaskSocket().url, 'ws://console.example:5173/api/ws?token=test-session')
})

test('仅有旧网关令牌时不能进入后台，登录页保留原目标地址', async t => {
  browser(t, '')
  await router.push('/dispatch?page=2')
  assert.equal(router.currentRoute.value.path, '/login')
  assert.equal(router.currentRoute.value.query.redirect, '/dispatch?page=2')
})
