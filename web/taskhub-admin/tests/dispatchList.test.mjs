/** 用可控的接口响应和虚拟时钟复现推送先于列表返回、后台断网两种情况。 */
import test from 'node:test' // 内置测试框架提供虚拟定时器。
import assert from 'node:assert/strict' // 严格比较行引用和任务顺序。
import { registerHooks } from 'node:module' // 仅替换任务接口，保留真实 Vue 响应式行为。

const pending = []
globalThis.listForTest = params => new Promise((resolve, reject) => pending.push({ params, resolve, reject }))
const hooks = registerHooks({
  resolve(name, context, next) {
    if (name !== '../api') return next(name, context)
    const source = 'export const listDispatch=globalThis.listForTest, connectTaskSocket=()=>(globalThis.testSocket={}), fetchDispatch=null, listApps=async()=>[]'
    return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent(source) }
  },
})
const store = await import('../src/stores/dispatchList.js')
hooks.deregister()
delete globalThis.listForTest

test('默认按组计数，同一计划不同轮次的记录互不覆盖', async () => {
  assert.equal(store.grouped.value, true)
  const query = store.loadPage(1, { workflow: '  每日订单  ' })
  const req = pending.shift()
  assert.equal(req.params.get('workflow'), '每日订单')
  assert.equal(req.params.get('grouped'), 'true')
  req.resolve({ items: [
    { task_id: 'root', workflow_id: 'a' }, { task_id: 'child', workflow_id: 'a' },
    { task_id: 'root', workflow_id: 'b' },
  ], total: 2 })
  await query
  assert.equal(store.total.value, 2)
  assert.equal(store.rows.value.length, 3)
  // 余下用例覆盖切回普通列表后的推送与筛选。
  store.grouped.value = false
})

test('兼容旧的单值筛选，清空时不发送空参数，空数组不视为筛选条件', async () => {
  const initial = store.loadPage(1, { job: 'alpha', device_id: 'A', status: '成功' })
  const req = pending.shift()
  req.resolve({ items: [], total: 0 })
  await initial
  assert.deepEqual(store.appliedFilter.job, ['alpha'])
  assert.deepEqual(store.appliedFilter.status, ['成功'])
  const cleared = store.resetFilters()
  const reset = pending.shift()
  reset.resolve({ items: [], total: 0 })
  await cleared
  assert.equal(store.hasActiveFilter.value, false)
  assert.deepEqual([...reset.params.keys()], ['limit', 'offset'])
})

test('首次连接补查缓存页，找回连接前已失败的飞书任务', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const initial = store.enterPage({ from: 'overview' })
  pending.shift().resolve({ items: [{ task_id: 'old' }], total: 1 })
  await initial
  globalThis.testSocket.onopen()
  t.mock.timers.tick(250)
  assert.equal(store.loading.value, false)
  pending.shift().resolve({ items: [{ task_id: 'split', job: 'feishu_link_split', status: '失败' }], total: 1 })
  await Promise.resolve()
  assert.equal(store.rows.value[0].task_id, 'split')
  store.leavePage()
})

test('静默补查保留实时新增行，失败退避且恢复后清除提示', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const old = { task_id: 'a' }
  const initial = store.enterPage({ from: 'overview' })
  pending.shift().resolve({ items: [old], total: 1 })
  await initial
  const original = store.rows.value[0]
  const refresh = store.loadPage(1, undefined, { quiet: true })
  store.applyWsEvent({ type: 'task_created', task: { task_id: 'b' } })
  pending.shift().resolve({ items: [old], total: 1 })
  await refresh
  assert.deepEqual(store.rows.value.map(row => row.task_id), ['b', 'a'])
  assert.equal(store.rows.value[1], original)
  t.mock.timers.tick(250)
  pending.shift().reject(new Error('临时断网'))
  await Promise.resolve()
  assert.equal(store.listError.value, '')
  assert.match(store.syncError.value, /临时断网/)
  assert.equal(store.loading.value, false)
  t.mock.timers.tick(999)
  assert.equal(pending.length, 0)
  t.mock.timers.tick(1)
  pending.shift().resolve({ items: [{ task_id: 'b' }, old], total: 2 })
  await Promise.resolve()
  assert.equal(store.syncError.value, '')
  assert.equal(store.rows.value[1], original)
})

test('领取推送先到时，迟到的入队响应不能覆盖同一毫秒内的执行状态', async () => {
  const task = { task_id: 'x', status: '排队中', updated_at: '2026-01-01T00:00:00.123001Z' }
  const initial = store.loadPage(1)
  pending.shift().resolve({ items: [task], total: 1 })
  await initial
  const stale = { ...task }
  store.applyWsEvent({ type: 'task_updated', task: { ...task, status: '执行中', updated_at: '2026-01-01T00:00:00.123002Z' } })
  store.applyTaskResponse(null, stale)
  store.applyWsEvent({ type: 'task_updated', task: stale })
  assert.equal(store.rows.value[0].status, '执行中')
  const refresh = store.loadPage(1, undefined, { quiet: true })
  pending.shift().resolve({ items: [stale], total: 1 })
  await refresh
  assert.equal(store.rows.value[0].status, '执行中')
})

test('按参数搜索时，简略推送保留命中行并由服务端确认新增行', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const initial = store.enterPage({ from: 'overview', q: 'recExample' })
  pending.shift().resolve({ items: [{ task_id: 'a', payload: { source: { record_id: 'recExample' } } }], total: 1 })
  await initial
  store.applyWsEvent({ type: 'task_updated', partial: true, task: { task_id: 'a', status: '执行中' } })
  store.applyWsEvent({ type: 'task_created', partial: true, task: { task_id: 'b' } })
  assert.deepEqual(store.rows.value.map(row => row.task_id), ['a'])
  assert.equal(store.rows.value[0].status, '执行中')
  t.mock.timers.tick(250)
  pending.shift().resolve({ items: [{ task_id: 'b' }, { task_id: 'a' }], total: 2 })
  await Promise.resolve()
  assert.equal(store.rows.value.length, 2)
})

test('关键词筛选忽略无关应用，离开页面后多次变更只在返回时补查一次', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const initial = store.enterPage({ from: 'overview' })
  pending.shift().resolve({ items: [], total: 0 })
  await initial
  Object.assign(store.filter, { q: 'recExample', job: ['alpha', 'beta'] })
  const row = { task_id: 'a', job: 'alpha', status: '排队中' }
  const search = store.loadPage(2, store.filter)
  pending.shift().resolve({ items: [row], total: 51 })
  await search
  const unrelated = { type: 'task_updated', task: { task_id: 'c', job: 'other' } }
  store.applyWsEvent(unrelated)
  t.mock.timers.tick(300)
  assert.equal(pending.length, 0)
  store.leavePage()
  store.applyWsEvent(unrelated)
  const unmodified = store.enterPage()
  t.mock.timers.tick(300)
  assert.equal(pending.length, 0)
  await unmodified

  // 先安排一次刷新，再切走，验证已挂起的计时器也会收回。
  store.applyWsEvent({ type: 'task_created', task: { task_id: 'b', job: 'beta' } })
  store.leavePage()
  for (const status of ['执行中', '失败']) {
    store.applyWsEvent({ type: 'task_updated', partial: true, task: { ...row, status, has_error: status === '失败' } })
    t.mock.timers.tick(300)
  }
  store.applyWsEvent({ type: 'task_resync' })
  t.mock.timers.tick(5000)
  assert.equal(pending.length, 0)
  assert.equal(store.rows.value[0].status, '失败')
  const resumed = store.enterPage()
  assert.equal(store.loading.value, false)
  assert.equal(pending.length, 1)
  const req = pending.shift()
  assert.equal(req.params.get('q'), 'recExample')
  assert.deepEqual(req.params.getAll('job'), ['alpha', 'beta'])
  assert.equal(req.params.get('offset'), '50')
  req.resolve({ items: [{ ...row, status: '失败', error: '失败详情' }], total: 51 })
  await resumed
  assert.equal(store.rows.value[0].error, '失败详情')
  t.mock.timers.tick(5000)
  assert.equal(pending.length, 0)
})

test('多选使用重复参数，未提交的选择不会改变翻页和推送过滤', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const selection = { job: ['demo', 'a&b'], device_id: ['A', 'B'], status: ['排队中', '执行中'] }
  const initial = store.loadPage(1, selection)
  const first = pending.shift()
  selection.job.pop()
  first.resolve({ items: [], total: 75 })
  await initial
  const next = store.loadPage(2)
  const req = pending.shift()
  const row = { task_id: 'multi', job: 'a&b', device_ids: ['C', 'A'], status: '排队中' }
  req.resolve({ items: [row], total: 75 })
  await next
  assert.equal(req.params.get('offset'), '50')
  assert.deepEqual(req.params.getAll('job'), ['demo', 'a&b'])
  assert.deepEqual(req.params.getAll('device_id'), ['A', 'B'])
  assert.deepEqual(req.params.getAll('status'), ['排队中', '执行中'])
  store.applyWsEvent({ type: 'task_updated', task: { ...row, status: '执行中', device_ids: [], executed_device_id: 'B' } })
  assert.equal(store.rows.value[0].status, '执行中')
  store.applyWsEvent({ type: 'task_updated', task: { ...row, status: '失败' } })
  assert.deepEqual(store.rows.value, [])
  // 主动查询覆盖刚触发的静默补查，避免本轮虚拟时钟关闭后留下未处理回调。
  const reset = store.resetFilters()
  pending.shift().resolve({ items: [], total: 0 })
  await reset
})

test('总览入口只应用链接条件并从第一页查询，返回普通菜单保留用户多选', async () => {
  const old = store.loadPage(2, { q: '旧关键词', device_id: ['X'] })
  pending.shift().resolve({ items: [{ task_id: 'old' }], total: 70 })
  await old
  const overview = store.enterPage({ from: 'overview', job: 'demo', status: '失败' })
  const req = pending.shift()
  req.resolve({ items: [{ task_id: 'new' }], total: 1 })
  await overview
  assert.equal(req.params.get('offset'), '0')
  assert.deepEqual({ ...store.filter }, { workflow: '', q: '', job: ['demo'], device_id: [], status: ['失败'] })
  Object.assign(store.filter, { status: ['成功', '执行中'] })
  const changed = store.load()
  pending.shift().resolve({ items: [{ task_id: 'now' }], total: 1 })
  await changed
  store.leavePage()
  await store.enterPage({})
  assert.equal(pending.length, 0)
  assert.deepEqual(store.filter.status, ['成功', '执行中'])
})
