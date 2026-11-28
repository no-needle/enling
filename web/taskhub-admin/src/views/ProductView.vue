<template>
  <div>
    <el-form :inline="true" class="toolbar">
      <el-form-item label="渠道">
        <el-input v-model="filter.channel" clearable placeholder="抖音" />
      </el-form-item>
      <el-form-item label="店铺">
        <el-input v-model="filter.shop" clearable />
      </el-form-item>
      <el-form-item label="状态">
        <el-select v-model="filter.status" clearable placeholder="全部" style="width: 120px">
          <el-option v-for="s in statuses" :key="s" :label="s" :value="s" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" @click="load">查询</el-button>
        <el-button type="success" @click="showCreate = true">入队</el-button>
      </el-form-item>
    </el-form>

    <el-table :data="rows" v-loading="loading" border stripe>
      <el-table-column prop="task_id" label="task_id" min-width="150" />
      <el-table-column prop="channel" label="渠道" width="90" />
      <el-table-column prop="shop" label="店铺" min-width="140" />
      <el-table-column prop="link_no" label="链接编号" width="130" />
      <el-table-column prop="record_id" label="record_id" width="120" />
      <el-table-column prop="status" label="状态" width="90" />
      <el-table-column prop="consumer" label="consumer" width="100" />
      <el-table-column prop="error" label="error" min-width="120" show-overflow-tooltip />
      <el-table-column label="操作" width="180" fixed="right">
        <template #default="{ row }">
          <el-button
            size="small"
            :disabled="row.status === '成功' || row.status === '失败'"
            @click="onCancel(row)"
          >
            取消
          </el-button>
          <el-button size="small" type="warning" @click="onRequeue(row)">重入队</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="showCreate" title="渠道任务入队（兼容）" width="480px">
      <el-form label-width="100px">
        <el-form-item label="渠道" required>
          <el-input v-model="form.channel" />
        </el-form-item>
        <el-form-item label="店铺" required>
          <el-input v-model="form.shop" />
        </el-form-item>
        <el-form-item label="链接编号">
          <el-input v-model="form.link_no" />
        </el-form-item>
        <el-form-item label="record_id">
          <el-input v-model="form.record_id" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="onCreate">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  cancelProduct,
  createProduct,
  listProduct,
  requeueProduct,
} from '../api'

const statuses = ['排队中', '执行中', '成功', '失败']
const loading = ref(false)
const creating = ref(false)
const showCreate = ref(false)
const rows = ref([])
const filter = reactive({ channel: '', shop: '', status: '' })
const form = reactive({
  channel: '抖音',
  shop: '示例店铺',
  link_no: '',
  record_id: '',
})

async function load() {
  loading.value = true
  try {
    rows.value = await listProduct({
      channel: filter.channel || undefined,
      shop: filter.shop || undefined,
      status: filter.status || undefined,
    })
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  } finally {
    loading.value = false
  }
}

async function onCreate() {
  creating.value = true
  try {
    await createProduct({ ...form })
    ElMessage.success('已入队')
    showCreate.value = false
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '创建失败')
  } finally {
    creating.value = false
  }
}

async function onCancel(row) {
  try {
    await cancelProduct(row.task_id)
    ElMessage.success('已取消')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '取消失败')
  }
}

async function onRequeue(row) {
  try {
    await requeueProduct(row.task_id)
    ElMessage.success('已重入队')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '重入队失败')
  }
}

onMounted(load)
</script>

<style scoped>
.toolbar {
  margin-bottom: 8px;
}
</style>
