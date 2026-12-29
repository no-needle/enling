/** 验证独立应用无需修改页面即可显示字段，并覆盖旧网关和手工 JSON 输入。 */
import test from 'node:test' // 使用 Node 内置运行器，不依赖后端服务。
import assert from 'node:assert/strict' // 严格区分布尔值、字符串和缺失字段。
import { editField, jobForm, parseFields, refreshCatalog } from '../src/formCatalog.js'

test('表单遵循当前网关声明，旧版兼容项不会混入新目录', () => {
  const rule = { fields: [{ key: 'enabled', label: '启用', type: 'boolean' }] }
  refreshCatalog({ jobs: { example: rule }, prepare: 'prepare', downgrade_channels: {}, live_downgrade: [] })
  assert.equal(jobForm('example'), rule)
  assert.deepEqual(jobForm('doudian_publish'), {})
  assert.deepEqual(jobForm('constructor'), {})
  refreshCatalog(undefined)
  assert.equal(jobForm('doudian_publish').publish, true)
  assert.equal(jobForm('feishu_kwai_video_sync').no_account, true)
  assert.deepEqual(jobForm('example'), {})
})

test('编辑单个字段保留隐藏参数、长编号和显式关闭，清空后恢复缺省', () => {
  const payload = { nested: { value: [1, 2] }, record_id: '12345678901234567890' }
  const text = editField(JSON.stringify(payload), 'enabled', false)
  assert.deepEqual(parseFields(text), { ...payload, enabled: false })
  assert.deepEqual(parseFields(editField(text, 'enabled', undefined)), payload)
  assert.deepEqual(parseFields(editField(text, 'record_id', '')), { nested: payload.nested, enabled: false })
})

test('未完成或无法安全解析的 JSON 不会被快捷控件覆盖', () => {
  for (const text of ['{', 'null', '[]', '{"id":12345678901234567890}', '{"n":1e400}']) {
    assert.equal(parseFields(text), null)
    assert.equal(editField(text, 'enabled', true), text)
  }
})
