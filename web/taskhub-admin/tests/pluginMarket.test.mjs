/** 编译真实市场组件，验证历史版本选择不影响另一家库的默认值。 */
import test from 'node:test' // Node 测试运行器独立运行市场用例。
import assert from 'node:assert/strict' // 严格检查选中包的摘要，不能只比较展示名。
import { readFileSync } from 'node:fs' // 从源码直接读取当前组件。
import { parse, compileScript } from 'vue/compiler-sfc' // 使用 Vue 编译器保留真实计算属性。

test('同名应用按编号隔离，版本按数字排序，设备目标优先且支持历史名称搜索', async () => {
  const file = new URL('../src/views/PluginMarket.vue', import.meta.url)
  const script = compileScript(parse(readFileSync(file,'utf8')).descriptor, {id:'market-test'})
  // 内存模块无法解析相对路径。保留 Vue，替换网络和弹窗以确保测试不触发安装。
  const code = script.content.replaceAll("'vue'", JSON.stringify(import.meta.resolve('vue')))
    // 版本列表测试不挂载发布弹窗，避免 data URL 解析本地 Vue 子组件。
    .replace("import ApplicationReleases from './ApplicationReleases.vue'", 'const ApplicationReleases={}')
    .replace(/import .* from 'element-plus'/, 'const ElMessage={}, ElMessageBox={}')
    .replace(/import .* from '..\/api'/, 'const pluginRequest=null, createApp=null')
  const {default: view} = await import('data:text/javascript,'+encodeURIComponent(code))
  const vm = view.setup({}, {emit(){}, expose(){}})
  const items = [
    {id:'a',name:'旧名',version:'1.9.0',sha:'old'},
    {id:'a',name:'预检',version:'1.10.0',sha:'new'},
    {id:'b',name:'预检',version:'1.0.0',sha:'other'},
  ]
  vm.device.value='demo'
  vm.library.value={items,devices:['demo'],targets:[{device:'demo',sha:'old',state:'已安装'}]}
  vm.remote.value=items
  assert.equal(vm.local.value.length,2)
  assert.equal(vm.local.value[0].sha,'old')
  assert.equal(vm.official.value[0].sha,'new')
  vm.localChoices.value.a='new'
  vm.keyword.value='旧名'
  assert.equal(vm.local.value.length,1)
  assert.equal(vm.local.value[0].sha,'new')
  assert.equal(vm.local.value[0].target.sha,'old')
})
