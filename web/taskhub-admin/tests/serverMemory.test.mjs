/** 在 Node 中渲染真实卡片，验证时间轴、断点和不可用状态，不连接线上 Server。 */
// Node 内置测试与断言负责检查最终渲染的文字和 SVG。
import test from 'node:test'
import assert from 'node:assert/strict'
// 从测试文件定位 Vite 根目录，允许从仓库根目录运行测试。
import { fileURLToPath } from 'node:url'
// Vite 使用管理端现有 Vue 插件解析单文件组件，关闭热更新以免占用开发端口。
import { createServer } from 'vite'
// Vue 的服务端渲染器无需浏览器即可检查模板与计算属性的组合结果。
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

test('内存卡片按实际采样时间绘制，缺测时不连线、不补零、不显示实时状态', async t => {
  const root = fileURLToPath(new URL('../', import.meta.url))
  const server = await createServer({ root, server: { middlewareMode: true, hmr: false, watch: null } })
  t.after(() => server.close())
  const { default: Card } = await server.ssrLoadModule('/src/components/ServerMemory.vue')
  const now = 1800000000
  const gib = 1024 ** 3
  const samples = Array.from({ length: 2880 }, (_, i) => [
    now - (2879 - i) * 30, (i < 1440 ? 2 : 6) * gib, 8 * gib,
  ])
  const data = { now, interval: 30, samples, current: samples.at(-1) }
  // 去掉 Vue 为 scoped 样式生成的哈希属性，让断言只依赖可见内容。
  const render = async (data, failed = false) =>
    (await renderToString(h(Card, { data, failed }))).replace(/ data-v-[\da-f]+/g, '')
  const full = await render(data)
  assert.match(full, /6\.00 \/ 8\.00 GiB/)
  assert.match(full, /峰值 <b>75\.0%/)
  assert.match(full, /平均 <b>50\.0%/)
  assert.equal(full.match(/<g>/g)?.length, 1)
  const gap = await render({ ...data, samples: [samples[0], data.current], current: null })
  assert.equal(gap.match(/<g>/g)?.length, 2)
  assert.match(gap, /采样不可用/)
  assert.match(await render({ ...data, samples: [data.current] }), /平均 <b>75\.0%/)
  const offline = await render(data, true)
  assert.match(offline, /更新失败/)
  assert.doesNotMatch(offline, />实时</)
  assert.match(await render(null, true), /无法获取内存记录/)
})
