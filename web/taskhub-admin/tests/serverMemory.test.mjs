/** 在 Node 中渲染真实卡片，验证两种内存来源、时间轴和不可用状态，不连接线上 Server。 */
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

test('整机和容器共用一张卡片，各自展示当前读数和近一天历史', async t => {
  const root = fileURLToPath(new URL('../', import.meta.url))
  const server = await createServer({ root, server: { middlewareMode: true, hmr: false, watch: null } })
  t.after(() => server.close())
  const { default: Card } = await server.ssrLoadModule('/src/components/ServerMemory.vue')
  const now = 1800000000
  const gib = 1024 ** 3
  const mib = 1024 ** 2
  const samples = Array.from({ length: 2880 }, (_, i) => [
    now - (2879 - i) * 30, (i < 1440 ? 2 : 6) * gib, 8 * gib,
  ])
  const data = { now, interval: 30, samples, current: samples.at(-1) }
  // 两次容器采样的上限不同，按字节统计时平均值应是 72 MiB，不受上限变化影响。
  const points = [[now - 43200, 48 * mib, 4 * gib], [now, 96 * mib, 8 * gib]]
  const container = { samples: points, current: points.at(-1), limited: false }
  const dual = { ...data, source: 'windows', container }

  async function render(data, { failed = false, selectContainer = false, preferAvailable = false, pointer } = {}) {
    // 服务端渲染不会派发 DOM 事件。在真实 setup 返回后切换选项、模拟指针坐标，
    // 让同一模板生成对应的曲线和浮层，不为测试增加组件对外参数。
    const view = { ...Card, setup(props, context) {
      const state = Card.setup(props, context)
      if (selectContainer) state.showContainer.value = true
      if (pointer != null) state.inspect({
        clientX: pointer, currentTarget: { getBoundingClientRect: () => ({ left: 0, width: 200 }) },
      })
      return state
    } }
    // 去掉 Vue 为 scoped 样式生成的哈希属性，让断言只依赖可见内容。
    return (await renderToString(h(view, { data, failed, preferAvailable }))).replace(/ data-v-[\da-f]+/g, '')
  }

  await t.test('旧版来源未知，原生运行无容器，缺测区间不连线、不补零', async () => {
    const full = await render(data)
    assert.doesNotMatch(full, /Windows 整机|Server 容器/)
    assert.match(full, /6\.00 \/ 8\.00 GiB/)
    assert.match(full, /峰值 <b>75\.0%/)
    assert.match(full, /平均 <b>50\.0%/)
    assert.equal(full.match(/<g>/g)?.length, 1)
    const gap = await render({ ...data, source: 'linux', container: null, samples: [samples[0], data.current], current: null })
    assert.equal(gap.match(/<g>/g)?.length, 2)
    assert.match(gap, /整机内存/)
    assert.doesNotMatch(gap, /Windows 整机|Server 容器/)
    assert.match(gap, /采样不可用/)
    assert.match(await render({ ...data, samples: [data.current] }), /平均 <b>75\.0%/)
  })

  await t.test('并排显示实时读数，默认整机曲线，只在明确配置限额时标注限额', async () => {
    const full = await render(dual)
    assert.match(full, /Windows 整机/)
    assert.match(full, /6\.00 \/ 8\.00 GiB/)
    assert.match(full, /Server 容器/)
    assert.match(full, /96\.0 MiB/)
    assert.match(full, /Docker 共享 8\.00 GiB/)
    assert.doesNotMatch(full, /限额/)
    assert.match(full, /平均 <b>50\.0%/)
    assert.equal(full.match(/<button/g)?.length, 2)
    assert.equal(full.match(/aria-pressed="true"/g)?.length, 1)
    const limited = await render({ ...dual, container: { ...container, limited: true } })
    assert.match(limited, /限额 8\.00 GiB/)
    const small = await render({ ...dual, container: { ...container, limited: true, current: [now, 96 * mib, 256 * mib] } })
    assert.match(small, /限额 256 MiB/)
  })

  await t.test('容器曲线按 MiB 自适应纵轴，悬停显示样本的北京时间，空白处没有浮层', async () => {
    const chart = await render(dual, { selectContainer: true, pointer: 100 })
    assert.match(chart, /峰值 <b>96\.0 MiB/)
    assert.match(chart, /平均 <b>72\.0 MiB/)
    assert.equal(chart.match(/<g>/g)?.length, 2)
    assert.match(chart, /class="tip[^"]*"[^>]*>[^<]*01-15 04:00:00/)
    assert.match(chart, /48\.0 MiB/)
    const blank = await render(dual, { selectContainer: true, pointer: 150 })
    assert.doesNotMatch(blank, /class="tip/)
    // 指针移到空白后圆点回到末点。96 MiB 相对 8 GiB 只有约 1%，按用量缩放后应在上半区。
    assert.match(blank, /class="dot" style="[^"]*bottom:[5-9]\d(?:\.\d+)?%/)
    const empty = [now, 0, 8 * gib]
    const zero = await render({ ...dual, container: { ...container, samples: [empty], current: empty } }, { selectContainer: true })
    assert.match(zero, /平均 <b>0\.0 MiB/)
    assert.doesNotMatch(zero, /NaN|Infinity/)
  })

  await t.test('整机未接入或上报超时时不挪用容器数据，仍能切换到容器历史', async () => {
    const missing = { ...dual, source: 'host_unavailable', current: null, samples: [] }
    // 首页没有整机采样时直接显示容器曲线，独立使用组件时仍保留原始默认选择。
    assert.match(await render(missing, { preferAvailable: true }), /平均 <b>72\.0 MiB/)
    const host = await render(missing)
    assert.match(host, /未接入或上报超时/)
    assert.match(host, /96\.0 MiB/)
    assert.doesNotMatch(host, /<svg|>实时</)
    const chart = await render(missing, { selectContainer: true })
    assert.match(chart, /平均 <b>72\.0 MiB/)
    assert.match(chart, />实时</)
    const stale = await render({ ...missing, samples: [samples[0]] })
    assert.match(stale, /上报超时/)
    assert.match(stale, /峰值 <b>25\.0%/)
    assert.doesNotMatch(stale, />实时</)
  })

  await t.test('容器采样中断时保留曲线，整机仍有实时读数', async () => {
    const missing = { ...dual, container: { ...container, current: null } }
    const chart = await render(missing, { selectContainer: true })
    assert.match(chart, /采样不可用/)
    assert.match(chart, /上次采样/)
    assert.match(chart, /峰值 <b>96\.0 MiB/)
    assert.doesNotMatch(chart, />实时<|Docker 共享/)
    assert.match(await render(missing), />实时</)
  })

  await t.test('请求失败时两组读数同时失效，保留上次历史', async () => {
    for (const selectContainer of [false, true]) {
      const offline = await render(dual, { failed: true, selectContainer })
      assert.match(offline, /更新失败/)
      assert.match(offline, /上次采样/)
      assert.doesNotMatch(offline, />实时<|>现在<|6\.00 \/ 8\.00 GiB|Docker 共享/)
      assert.match(offline, /<svg/)
    }
    assert.match(await render(null, { failed: true }), /无法获取内存记录/)
  })
})
