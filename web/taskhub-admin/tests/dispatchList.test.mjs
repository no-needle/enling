/** 用可控的接口响应和虚拟时钟复现推送先于列表返回、后台断网两种情况。 */
import test from 'node:test' // 内置测试框架提供虚拟定时器。
import assert from 'node:assert/strict' // 严格比较行引用和任务顺序。
import { registerHooks } from 'node:module' // 仅替换任务接口，保留真实 Vue 响应式行为。

const pending = []
globalThis.listForTest = () => new Promise((resolve, reject) => pending.push({ resolve, reject }))
const hooks = registerHooks({
  resolve(name, context, next) {
    if (name !== '../api') return next(name, context)
    const source = 'export const listDispatch=globalThis.listForTest, connectTaskSocket=null, fetchDispatch=null, listApps=null'
    return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent(source) }
  },
})
const store = await import('../src/stores/dispatchList.js')
hooks.deregister()
delete globalThis.listForTest

test('静默补查保留实时新增行，失败退避且恢复后清除提示', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const old = { task_id: 'a' }
  const initial = store.loadPage(1)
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
