/** 用真实弹窗的 setup 和 Vue 响应式状态验证独立更新，所有网关请求只发送给测试替身。 */
import test from 'node:test' // 内置测试框架负责逐个运行状态切换用例。
import assert from 'node:assert/strict' // 严格核对每次发送的设备和批次，避免误操作相邻行。
import { readFileSync } from 'node:fs' // 从工作区读取 Vue 单文件组件。
import { registerHooks } from 'node:module' // 在内存中加载编译结果，不启动前端服务或写入构建目录。
import { compileScript, parse } from 'vue/compiler-sfc' // 直接编译组件逻辑，避免在测试中重写一份业务规则。

const source = new URL('../src/views/ManagedUpdateDialog.vue', import.meta.url)
const script = compileScript(parse(readFileSync(source, 'utf8')).descriptor, { id: 'managed-update-test' })
let snapshot, requests, confirm
const hooks = registerHooks({
  resolve(name, context, next) {
    if (context.parentURL !== source.href) return next(name, context)
    // 无浏览器场景不启动轮询，保留真实的 ref、computed 和 watch。
    const stubs = {
      vue: "export * from '" + import.meta.resolve('vue') + "'; export const onUnmounted = () => {}",
      'element-plus': 'export const ElMessageBox = { confirm: (...args) => globalThis.updateConfirm(...args) }, ElMessage = { warning() {}, error() {} }',
      '../api': 'export const managedUpdate = (...args) => globalThis.updateRequest(...args)',
    }
    if (!(name in stubs)) return next(name, context)
    return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent(stubs[name]) }
  },
  load(url, context, next) {
    if (url === source.href) return { shortCircuit: true, format: 'module', source: script.content }
    return next(url, context)
  },
})
const { default: dialog } = await import(source.href)
hooks.deregister()

async function openDialog(t, state) {
  requests = []
  snapshot = { deployment_mode: 'windows', server_active: false, ...state }
  confirm = async () => {}
  globalThis.updateConfirm = (...args) => confirm(...args)
  globalThis.updateRequest = async (action, body) => {
    if (action === 'status') return structuredClone(snapshot)
    requests.push({ action, body })
    return {}
  }
  t.after(() => {
    delete globalThis.updateConfirm
    delete globalThis.updateRequest
  })
  const devices = ['a', 'b', 'c', 'd'].map(device_id => ({ device_id, enabled: device_id !== 'd' }))
  const vm = dialog.setup({ devices }, { expose() {} })
  vm.visible.value = true
  vm.restoreConfigOnRefresh.value = true
  await vm.refresh()
  return vm
}

test('Server 排空期间可全选其余设备，跳过重启中和未启用的设备', async t => {
  const vm = await openDialog(t, {
    scope: 'server', phase: 'drain', server_active: true,
    workers: { a: { status: '重启中', batch: 'a1' }, b: { status: '失败', batch: 'b1' } },
  })
  assert.equal(vm.exclusive.value, false)
  assert.equal(vm.canAbort.value, true)
  assert.deepEqual(vm.selected.value, [])
  assert.deepEqual(vm.selectableIds.value, ['b', 'c'])
  vm.selected.value = [...vm.selectableIds.value]
  await vm.start(vm.scope.value)
  assert.deepEqual(Object.keys(requests[0].body.workers), ['b', 'c'])
  assert.equal(requests[0].body.server, null)
  assert.deepEqual(vm.selected.value, [])
})

test('Worker 失败只影响本行，可按批次重试、结束或另行更新 Server', async t => {
  const vm = await openDialog(t, {
    scope: 'worker', phase: 'blocked',
    workers: { a: { status: '失败', apply_sent: true, batch: 'a2', target: 'first', reported_version: 'other' } },
  })
  assert.equal(vm.showPhase.value, false)
  assert.equal(vm.canAbort.value, false)
  assert.equal(vm.canActOnWorker({ batch: 'b1', status: '检查中' }), true)
  assert.equal(vm.canActOnWorker({ batch: 'c1', status: '已检查' }), false)
  await vm.workerAction('a', vm.state.value.workers.a, 'retry')
  assert.deepEqual(requests[0], { action: 'worker-action', body: { device: 'a', batch: 'a2', action: 'retry' } })
  confirm = async () => { throw new Error('用户取消') }
  await vm.workerAction('a', vm.state.value.workers.a, 'cancel')
  assert.equal(requests.length, 1)
  confirm = async () => {}
  await vm.workerAction('a', vm.state.value.workers.a, 'cancel')
  assert.deepEqual(requests[1], { action: 'worker-action', body: { device: 'a', batch: 'a2', action: 'cancel' } })
  vm.scope.value = 'server'
  await vm.start(vm.scope.value)
  assert.equal(requests[2].body.scope, 'server')
  assert.deepEqual(requests[2].body.workers, {})
})

test('确认期间批次或可选设备改变时，旧确认不会发出任何命令', async t => {
  const vm = await openDialog(t, {
    scope: 'worker', phase: 'blocked', workers: { a: { status: '失败', apply_sent: true, batch: 'a1' } },
  })
  confirm = async () => {
    snapshot.workers.a.batch = 'a2'
    await vm.refresh()
  }
  await vm.workerAction('a', vm.state.value.workers.a, 'cancel')
  vm.selected.value = ['b', 'c']
  confirm = async () => {
    snapshot.workers.c = { status: '等待', batch: 'c1' }
    await vm.refresh()
  }
  await vm.start(vm.scope.value)
  assert.deepEqual(vm.selected.value, ['b'])
  assert.deepEqual(requests, [])
})

test('旧混合批次仍锁住发起入口，不能把整批操作发给单台设备', async t => {
  const vm = await openDialog(t, {
    scope: 'legacy', phase: 'blocked', resume_phase: 'prepare', server_active: true,
    workers: { a: { status: '失败', batch: 'legacy' } },
  })
  assert.equal(vm.exclusive.value, true)
  assert.equal(vm.canAbort.value, true)
  assert.equal(vm.canActOnWorker(vm.state.value.workers.a), false)
})
