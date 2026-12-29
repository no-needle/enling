<template>
  <template v-if="fields.length">
    <el-alert v-if="!payload" type="warning" :closable="false" title="请先检查 JSON 对象格式，长编号请用字符串。" />
    <template v-else>
      <el-form-item v-for="field in fields" :key="field.key" :label="field.label">
        <el-select v-if="field.type === 'boolean'" :model-value="payload[field.key]"
          clearable placeholder="使用应用默认值" @update:model-value="change(field.key, $event)">
          <el-option label="是" :value="true" />
          <el-option label="否" :value="false" />
        </el-select>
        <el-input v-else :model-value="payload[field.key] ?? ''" clearable
          @update:model-value="change(field.key, $event)" />
      </el-form-item>
    </template>
  </template>
</template>

<script setup>
// Vue 计算属性直接跟随 JSON 文本，切换应用时不会遗留另一个任务的字段值。
import { computed } from 'vue'
import { editField, jobForm, parseFields } from '../formCatalog'

const props = defineProps({ job: String, modelValue: String })
const emit = defineEmits(['update:modelValue'])
const fields = computed(() => jobForm(props.job).fields || [])
const payload = computed(() => parseFields(props.modelValue))

function change(key, value) {
  emit('update:modelValue', editField(props.modelValue, key, value))
}
</script>
