<template>
  <div v-loading="loading">
    <el-alert v-if="!loading && !current" :title="error || '暂无设备回报可运行的版本，请检查安装和同步状态。'" :closable="false" type="warning" />
    <template v-if="current">
      <el-form-item label="插件版本">
        <el-select v-model="version" :disabled="!!lockedVersion">
          <el-option v-for="v in versions" :key="v.version" :value="v.version" :label="v.version" />
        </el-select>
        <span>可匹配设备 · {{ current.devices.join('、') }}</span>
      </el-form-item>
      <el-form-item v-for="f in fields" :key="f.key" :label="f.label" required>
        <div v-if="f.kind==='files'" style="width:100%">
          <div v-for="(item,i) in values[f.key]" :key="i" class="file">
            <el-select v-model="item.type" style="width:124px">
              <el-option v-for="opt in f.options" :key="opt" :value="opt" :label="opt" />
            </el-select>
            <el-input v-model="item.file" placeholder="图片相对路径" />
            <el-button :disabled="values[f.key].length===1" @click="values[f.key].splice(i,1)">删除</el-button>
          </div>
          <el-button link type="primary" :disabled="values[f.key].length>=100" @click="values[f.key].push({type:f.options[0],file:''})">＋ 添加图片</el-button>
          <div>{{ f.hint }}</div>
        </div>
        <el-input v-else v-model="values[f.key]" :type="f.kind==='integers'?'textarea':'text'" :rows="4" :placeholder="f.hint" />
      </el-form-item>
      <el-form-item v-if="!fields.length" label="任务参数 JSON">
        <el-input v-model="raw" type="textarea" :rows="6"/>
      </el-form-item>
    </template>
    <el-button link @click="load">刷新可用设备</el-button>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { pluginRequest } from '../api'
const props = defineProps({job:String, defaults:String, lockedVersion:String})
const versions=ref([]), version=ref(''), values=ref({}), raw=ref(props.defaults)
const loading=ref(false), error=ref('')
const current=computed(()=>versions.value.find(v=>v.version===version.value))
const fields=computed(()=>current.value?.fields || [])
watch(version,()=>{
  values.value=Object.fromEntries(fields.value.map(f=>[f.key,f.kind==='files'?[{type:f.options[0],file:''}]:'']))
})
async function load(){
  loading.value=true
  error.value=''
  try {
    versions.value=await pluginRequest('/forms/'+encodeURIComponent(props.job))
    // 模板固定的版本离线时阻止提交，不能自动退回另一版表单。
    if(props.lockedVersion) version.value=props.lockedVersion
    else if(!current.value) version.value=versions.value[0]?.version || ''
  } catch {
    versions.value=[]
    error.value='读取插件配置失败，请刷新重试'
  } finally { loading.value=false }
}
function payload(devices){
  if(loading.value || !current.value) throw Error('请先确认有可运行的设备')
  if(devices.length && !devices.some(d=>current.value.devices.includes(d))) throw Error('所选设备未安装该版本')
  const result=JSON.parse(raw.value || '{}')
  if(!result || Array.isArray(result) || typeof result!=='object') throw Error('参数必须为对象')
  for(const f of fields.value){
    const v=values.value[f.key]
    if(f.kind==='files'){
      if(v.some(item=>!item.file.trim())) throw Error('请补全图片路径')
      result[f.key]=v.map(item=>({type:item.type,file:item.file.trim()}))
    } else {
      if(!v.trim()) throw Error('请填写'+f.label)
      if(f.kind==='integers'){
        const lines=v.trim().split(/[\s,，]+/)
        if(lines.some(n=>!/^[-]?\d+$/.test(n)||!Number.isSafeInteger(Number(n)))) throw Error('请按分填写整数金额')
        result[f.key]=lines.map(Number)
      } else result[f.key]=v.trim()
    }
  }
  return {...result,_plugin_version:version.value}
}
defineExpose({payload})
load()
</script>
<style scoped>.file{display:grid;grid-template-columns:auto 1fr auto;gap:6px;margin-bottom:8px}</style>