<template>
  <section v-loading="loading" class="releases">
    <header>
      <strong>独立应用与 SDK</strong>
      <el-button size="small" @click="refresh">刷新</el-button>
      <el-button size="small" type="primary" plain @click="file.click()">上传签名包</el-button>
      <input hidden ref="file" type="file" accept=".zip,.whl" @change="upload">
    </header>
    <p>选择上方设备后可切换版本。配置保留在设备本机，仅完整执行器支持独立应用。</p>
    <el-table :data="data.items" row-key="sha" empty-text="尚未发布独立应用或 SDK" max-height="360">
      <el-table-column label="名称" min-width="180" prop="name" />
      <el-table-column label="版本" width="110" prop="version" />
      <el-table-column label="当前设备" min-width="145">
        <template #default="{row}">
          <span v-if="row.kind==='sdk'">SDK</span>
          <span v-else-if="bound(row)">{{ bound(row).state }} · {{ bound(row).profile || '默认' }}</span>
          <span v-else>未分配</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="155">
        <template #default="{row}">
          <el-button link type="primary" @click="download(row)">下载</el-button>
          <el-button v-if="row.kind==='application'" link type="primary" :disabled="!device" @click="assign(row)">版本与配置</el-button>
        </template>
      </el-table-column>
    </el-table>
  </section>
</template>

<script setup>
// Vue 管理设备选择和版本列表，Element Plus 二次确认避免误切换生产版本。
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { bindRelease, downloadRelease, pluginRequest } from '../api'
const props = defineProps({device:String})
const file = ref(null)
const loading = ref(false)
const data = ref({items:[],targets:[]})
const bound = row => data.value.targets.find(t => t.device===props.device && t.sha===row.sha)

async function perform(fn) {
  loading.value = true
  try { await fn() }
  catch (err) {
    if (!['cancel','close'].includes(err)) ElMessage.error(err.response?.data?.detail || '版本操作失败，请检查签名和服务状态')
  } finally { loading.value = false }
}
async function load() { data.value = await pluginRequest('/artifacts') }
function refresh() { return perform(load) }
onMounted(refresh)
function upload(event) {
  const selected = event.target.files[0]
  event.target.value = ''
  if (selected) return perform(async () => {
    await pluginRequest('/artifacts', selected)
    await load()
    ElMessage.success('已发布，尚未切换设备版本')
  })
}
function assign(row) {
  const device = props.device
  return perform(async () => {
    const {value} = await ElMessageBox.prompt('配置别名留空使用本应用默认配置。设备空闲时将切换至所选版本。',
      device + ' · ' + row.name + ' v' + row.version, {
        inputValue:bound(row)?.profile || '', inputPattern:/^[a-zA-Z0-9_-]{0,64}$/,
        inputErrorMessage:'仅支持字母、数字、下划线和短横线',confirmButtonText:'确认切换'
      })
    await bindRelease({device,sha:row.sha,profile:value || ''})
    await load()
  })
}
function download(row) {
  return perform(async () => {
    const blob = await downloadRelease(row.sha)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = row.kind==='sdk' ? row.name.replaceAll('-','_')+'-'+row.version+'-py3-none-any.whl' : row.name+'-'+row.version+'.zip'
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 1000)
  })
}
</script>

<style scoped>
.releases {margin:18px 0;padding:16px;border:1px solid var(--el-border-color);border-radius:12px}
header {display:flex;gap:8px;align-items:center;flex-wrap:wrap}
strong {margin-right:auto}
p {font-size:13px;color:var(--el-text-color-secondary);line-height:1.6}
</style>
