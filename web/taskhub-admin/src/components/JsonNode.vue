<template>
  <details v-if="isBranch" :open="expanded ?? depth < 2">
    <summary>
      <span v-if="label !== null">{{ JSON.stringify(label) }}: </span>
      {{ opening }}<span class="collapsed">…{{ closing }}</span>
    </summary>
    <div class="children">
      <JsonNode
        v-for="[key, child] in entries"
        :key="key"
        :label="Array.isArray(value) ? null : key"
        :value="child"
        :depth="depth + 1"
        :expanded="expanded"
      />
    </div>
    <div>{{ closing }}</div>
  </details>
  <div v-else>
    <span v-if="label !== null">{{ JSON.stringify(label) }}: </span>{{ JSON.stringify(value) }}
  </div>
</template>

<script setup>
// Vue 的 computed 根据当前节点生成子项，组件递归展示 JSON 对象和数组。
import { computed } from 'vue'

const props = defineProps({
  label: { type: String, default: null },
  value: { default: null },
  depth: { type: Number, default: 0 },
  expanded: { default: null },
})

const entries = computed(() => props.value !== null && typeof props.value === 'object'
  ? Object.entries(props.value)
  : [])
const isBranch = computed(() => entries.value.length > 0)
const opening = computed(() => Array.isArray(props.value) ? '[' : '{')
const closing = computed(() => Array.isArray(props.value) ? ']' : '}')
</script>

<style scoped>
summary {
  cursor: pointer;
}
details[open] > summary > .collapsed {
  display: none;
}
.children {
  padding-inline-start: 1.5em;
}
</style>
