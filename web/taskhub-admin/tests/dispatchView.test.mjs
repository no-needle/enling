/** 在内存中编译任务页，复用真实的详情接口和 Vue 状态，检查关联任务定位和设备展示。 */
import test from 'node:test' // 内置测试运行器隔离测试文件，结束后还原模拟的浏览器环境。
import assert from 'node:assert/strict' // 严格检查请求地址和设备名称。
import { readFileSync } from 'node:fs' // 读取当前任务页的单文件组件。
import { registerHooks } from 'node:module' // 用内存模块替代浏览器生命周期和弹窗。
import { compileScript, parse } from 'vue/compiler-sfc' // 提取真实组件的 setup 供测试调用。
import axios from 'axios' // 用自定义适配器记录请求，整个测试不访问网关。

const source = new URL('../src/views/DispatchView.vue', import.meta.url)
const script = compileScript(parse(readFileSync(source, 'utf8')).descriptor, { id: 'dispatch-test' })
const hooks = registerHooks({
  resolve(name, context, next) {
    if (!context.parentURL?.startsWith(new URL('../src/', import.meta.url).href)) return next(name, context)
    // 只替换需要 DOM 的部分，保留应用的列表缓存、任务详情接口和路由参数处理。
    const stubs = {
      vue: "export * from '" + import.meta.resolve('vue') + "'; export const onMounted=()=>{}, onActivated=onMounted, onDeactivated=onMounted, onUnmounted=onMounted",
      'vue-router': 'export const useRoute=()=>({})',
      'element-plus': 'export const ElMessageBox={}, ElMessage={error(){}}',
      // 关联定位不挂载创建表单，避免将 Vue 子组件当成普通 JS 模块解析。
      '../components/AiDraftReview.vue': 'export default {}',
      './WorkflowBuilder.vue': 'export default {}',
      './PluginFields.vue': 'export default {}',
      '../components/TaskFields.vue': 'export default {}',
      '../components/JsonNode.vue': 'export default {}',
    }
    if (name in stubs) return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent(stubs[name]) }
    return next(name.startsWith('.') && !name.endsWith('.js') ? name + '.js' : name, context)
  },
  load(url, context, next) {
    if (url === source.href) return { shortCircuit: true, format: 'module', source: script.content }
    return next(url, context)
  },
})
const { default: view } = await import(source.href)
hooks.deregister()

test('关联任务按目标 ID 查询，不改变搜索条件、页码或当前列表', async t => {
  const calls = []
  const original = axios.defaults.adapter
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  t.after(() => {
    axios.defaults.adapter = original
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage)
    else delete globalThis.localStorage
  })
  Object.defineProperty(globalThis, 'localStorage', { value: { getItem: () => null }, configurable: true })
  axios.defaults.adapter = async config => {
    calls.push(config.url)
    return { data: { task_id: 'child', payload: { upstream_task_id: 'parent' } } }
  }
  const vm = view.setup({}, { expose() {} })
  vm.filter.q = '原关键词'
  vm.page.value = 2
  vm.rows.value = [{ task_id: 'parent', payload: { downstream_task_id: 'child' } }]
  await vm.viewPayload(vm.rows.value[0].payload.downstream_task_id)
  assert.deepEqual(calls, ['/api/admin/dispatch-tasks/child'])
  assert.equal(vm.detailTask.value.task_id, 'child')
  assert.equal(vm.filter.q, '原关键词')
  assert.equal(vm.page.value, 2)
  assert.equal(vm.rows.value[0].task_id, 'parent')
})

test('领取和完成后优先显示实际设备，周期任务回到待执行状态时显示候选', () => {
  const vm = view.setup({}, { expose() {} })
  const row = { device_ids: ['A', 'B'], executed_device_id: 'B' }
  for (const status of ['执行中', '成功', '失败', '取消中']) {
    assert.equal(vm.deviceLabel({ ...row, status }), 'B')
    assert.match(vm.deviceHint({ ...row, status }), /候选设备 A、B/)
  }
  for (const status of ['计划中', '等待重试', '排队中']) {
    assert.equal(vm.deviceLabel({ ...row, status }), 'A、B')
    assert.match(vm.deviceHint({ ...row, status }), /上次执行设备 B/)
  }
  assert.equal(vm.deviceLabel({ status: '排队中' }), '任意')
  assert.equal(vm.deviceLabel({ status: '成功', executed_device_id: 'B' }), 'B')
})
