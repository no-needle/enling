<template>
  <div class="management-page">
    <CatalogGrid title="账号组" :rows="rows" :loading="loading" row-key="shop_key"
      :search-fields="['shop_key', 'name', 'channel', 'platform', 'note']"
      :selectors="selectors"
      placeholder="搜索账号组编号、名称、渠道或平台">
      <template #actions>
        <el-button v-if="hasPerm('shop:write')" @click="openChannel">新增渠道</el-button>
        <el-button type="success" @click="openCreateShop">添加账号组</el-button>
        <el-button @click="load">刷新</el-button>
      </template>
      <el-table-column type="expand">
        <template #default="{ row }">
          <div class="accounts">
            <div class="accounts-bar">
              <strong>账号</strong>
              <el-button size="small" type="primary" @click="openCreateAccount(row)">
                添加账号
              </el-button>
            </div>
            <el-table :data="row.accounts || []" border size="small">
              <el-table-column prop="account_name" label="账号" />
              <el-table-column label="密码" width="90">
                <template #default="{ row: account }">
                  {{ account.has_password ? '已设置' : '未设置' }}
                </template>
              </el-table-column>
              <el-table-column label="手机号" min-width="120">
                <template #default="{ row: account }">
                  {{ account.phone || account.login_id || '—' }}
                </template>
              </el-table-column>
              <el-table-column v-if="isDoudian(row)" label="短信接码" width="110">
                <template #default="{ row: account }">
                  {{ account.use_fnyunhao == null ? '跟随设备' : account.use_fnyunhao ? '蜂鸟云号' : '数据库' }}
                </template>
              </el-table-column>
              <el-table-column label="登录设备" min-width="160">
                <template #default="{ row: account }">
                  {{ (account.login_device_ids || []).map(deviceLabel).join('、') || '未指定' }}
                </template>
              </el-table-column>
              <el-table-column prop="note" label="备注" />
              <el-table-column label="启用" width="70">
                <template #default="{ row: a }">
                  {{ a.enabled ? '是' : '否' }}
                </template>
              </el-table-column>
              <el-table-column label="操作" width="160">
                <template #default="{ row: a }">
                  <el-button size="small" @click="openEditAccount(row, a)">编辑</el-button>
                  <el-button size="small" type="danger" @click="onDeleteAccount(a)">
                    删除
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="shop_key" label="分组编号" width="140" />
      <el-table-column prop="name" label="账号组名称" min-width="140" />
      <el-table-column prop="channel" label="渠道" min-width="118" show-overflow-tooltip />
      <el-table-column prop="platform" label="平台" min-width="118" show-overflow-tooltip />
      <el-table-column label="账号数" width="90">
        <template #default="{ row }">{{ (row.accounts || []).length }}</template>
      </el-table-column>
      <el-table-column label="启用" width="80">
        <template #default="{ row }">
          <el-tag :type="row.enabled ? 'success' : 'info'" size="small">
            {{ row.enabled ? '是' : '否' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="180" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openEditShop(row)">编辑</el-button>
          <el-button size="small" type="danger" @click="onDeleteShop(row)">删除</el-button>
        </template>
      </el-table-column>
    </CatalogGrid>

    <el-dialog v-model="channelShow" title="新增渠道" width="min(440px, 94vw)">
      <el-form label-width="90px" @submit.prevent="saveChannel">
        <el-form-item label="渠道名称" required>
          <el-input v-model.trim="channelForm.name" maxlength="64" placeholder="例如 视频号" />
        </el-form-item>
        <el-form-item label="平台标识">
          <el-input v-model.trim="channelForm.platform" maxlength="64" placeholder="可选，例如 weixin" />
        </el-form-item>
        <el-alert type="info" :closable="false" title="渠道用于区分店铺、BI 等业务账号，新增渠道不会自动接入上架流程。" />
      </el-form>
      <template #footer>
        <el-button @click="channelShow = false">取消</el-button>
        <el-button type="primary" :loading="creatingChannel" @click="saveChannel">保存渠道</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="shopShow" :title="shopEditing ? '编辑账号组' : '添加账号组'" width="520px">
      <el-form label-width="100px">
        <el-form-item label="账号组名称" required>
          <el-input v-model="shopForm.name" placeholder="填写店铺名或 BI 业务名称，同渠道内唯一" />
        </el-form-item>
        <el-form-item label="分组编号">
          <el-input
            v-model="shopForm.shop_key"
            :disabled="shopEditing"
            placeholder="留空自动生成；手填编号须全局唯一"
          />
        </el-form-item>
        <el-form-item label="渠道">
          <el-select v-model="shopForm.channel" filterable allow-create default-first-option
            @change="selectChannel">
            <el-option v-for="item in channels" :key="item.name" :label="item.name" :value="item.name" />
          </el-select>
        </el-form-item>
        <el-form-item label="平台">
          <el-input v-model="shopForm.platform" placeholder="可选，随渠道自动填写" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="shopForm.note" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="shopForm.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="shopShow = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="onSaveShop">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="accShow" :title="accEditing ? '编辑账号' : '添加账号'" width="480px">
      <el-form label-width="100px">
        <el-form-item label="账号组">
          <el-input :model-value="accShopKey" disabled />
        </el-form-item>
        <el-form-item label="账号" required>
          <el-input v-model="accForm.account_name" placeholder="平台登录账号" />
        </el-form-item>
        <el-form-item label="密码">
          <el-input
            v-model="accForm.password"
            type="password"
            show-password
            :placeholder="accEditing ? '留空则不修改' : '平台登录密码'"
            autocomplete="new-password"
          />
        </el-form-item>
        <el-form-item label="手机号">
          <el-input v-model="accForm.phone" placeholder="短信登录 / 接码用" />
        </el-form-item>
        <el-form-item v-if="showSmsProvider" label="短信接码">
          <el-radio-group v-model="accForm.smsMode">
            <el-radio-button value="device">跟随设备</el-radio-button>
            <el-radio-button value="fnyunhao">蜂鸟云号</el-radio-button>
            <el-radio-button value="mysql">数据库</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="登录设备">
          <el-select
            v-model="accForm.login_device_ids"
            multiple
            filterable
            clearable
            :loading="loadingDevices"
            placeholder="选择一台或多台设备"
            style="width: 100%"
          >
            <el-option
              v-for="device in deviceOptions"
              :key="device.device_id"
              :label="deviceLabel(device.device_id)"
              :value="device.device_id"
              :disabled="!device.enabled && !accForm.login_device_ids.includes(device.device_id)"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="accForm.note" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="accForm.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="accShow = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="onSaveAccount">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
defineOptions({ name: 'ShopsView' })

import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { hasPerm } from '../auth'
import CatalogGrid from '../components/CatalogGrid.vue'
import {
  createAccount,
  createChannel,
  listChannels,
  createShop,
  deleteAccount,
  deleteShop,
  listDevices,
  listShops,
  updateAccount,
  updateShop,
} from '../api'

const loading = ref(false)
const saving = ref(false)
const rows = ref([])
const devices = ref([])
const loadingDevices = ref(false)

const channels = ref([])
// 表格在初始化时保留筛选字段引用，通过 getter 让异步加载和新建的空渠道也能显示。
const selectors = [
  { key: 'channel', label: '渠道', allowCreate: true,
    get options() { return channels.value.map(({ name }) => ({ label: name, value: name })) } },
  { key: 'shop_key', name: 'shopLabel', label: '账号组' },
]
const channelShow = ref(false)
const creatingChannel = ref(false)
const channelForm = reactive({ name: '', platform: '' })

function openChannel() {
  Object.assign(channelForm, { name: '', platform: '' })
  channelShow.value = true
}

function selectChannel(name) {
  // 切换到未关联平台的渠道时必须清空旧值，避免沿用上一家店的平台。
  shopForm.platform = channels.value.find(item => item.name === name)?.platform || ''
}

async function saveChannel() {
  if (creatingChannel.value) return
  if (!channelForm.name.trim()) return ElMessage.warning('请填写渠道名称')
  creatingChannel.value = true
  try {
    const created = await createChannel({ ...channelForm })
    channels.value.push(created)
    channelShow.value = false
    ElMessage.success('渠道已新增，可在添加账号组时选择')
  } catch (error) {
    if (error?.response?.status === 409) await load()
    ElMessage.error(error?.response?.data?.detail || '新增渠道失败')
  } finally {
    creatingChannel.value = false
  }
}

const shopShow = ref(false)
const shopEditing = ref(false)
const shopForm = reactive({
  shop_key: '',
  name: '',
  channel: '抖音',
  platform: 'doudian',
  note: '',
  enabled: true,
})

const accShow = ref(false)
const accEditing = ref(false)
const accShopKey = ref('')
const showSmsProvider = ref(false)
const isDoudian = shop => shop.platform === 'doudian' || shop.channel === '抖音'
const accId = ref(null)
const accForm = reactive({
  account_name: '',
  password: '',
  phone: '',
  smsMode: 'device',
  login_device_ids: [],
  note: '',
  enabled: true,
})

const deviceOptions = computed(() => {
  const missing = accForm.login_device_ids.filter((id) => !devices.value.some((device) => device.device_id === id))
  return [...devices.value, ...missing.map((device_id) => ({ device_id, enabled: false }))]
})

function deviceLabel(id) {
  const device = devices.value.find((item) => item.device_id === id)
  return device?.display_name && device.display_name !== id ? `${device.display_name}（${id}）` : id
}

async function loadDevices() {
  loadingDevices.value = true
  try {
    devices.value = await listDevices()
  } catch (e) {
    ElMessage.warning(e?.response?.data?.detail || e.message || '加载设备失败')
  } finally {
    loadingDevices.value = false
  }
}

async function load() {
  loading.value = true
  try {
    // 渠道只拼进筛选和确认文案，编辑、保存仍使用原始店名和固定编号。
    const [shops, items] = await Promise.all([listShops(), listChannels()])
    channels.value = items
    rows.value = shops.map(shop => ({
      ...shop,
      shopLabel: `${shop.channel || '未填渠道'} · ${shop.name}`,
    }))
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  } finally {
    loading.value = false
  }
}

function openCreateShop() {
  shopEditing.value = false
  shopForm.shop_key = ''
  shopForm.name = ''
  shopForm.channel = '抖音'
  shopForm.platform = 'doudian'
  shopForm.note = ''
  shopForm.enabled = true
  shopShow.value = true
}

function openEditShop(row) {
  shopEditing.value = true
  shopForm.shop_key = row.shop_key
  shopForm.name = row.name
  shopForm.channel = row.channel || ''
  shopForm.platform = row.platform || ''
  shopForm.note = row.note || ''
  shopForm.enabled = !!row.enabled
  shopShow.value = true
}

async function onSaveShop() {
  if (!shopForm.name.trim()) {
    ElMessage.error('请填写账号组名称')
    return
  }
  saving.value = true
  try {
    if (shopEditing.value) {
      await updateShop(shopForm.shop_key, {
        name: shopForm.name,
        channel: shopForm.channel,
        platform: shopForm.platform,
        note: shopForm.note,
        enabled: shopForm.enabled,
      })
    } else {
      await createShop({ ...shopForm })
    }
    ElMessage.success('已保存')
    shopShow.value = false
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function onDeleteShop(row) {
  try {
    await ElMessageBox.confirm(`删除账号组 ${row.shopLabel}（${row.shop_key}）及其账号？`, '确认', {
      type: 'warning',
    })
    await deleteShop(row.shop_key)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '删除失败')
  }
}

function openCreateAccount(shop) {
  accEditing.value = false
  accShopKey.value = shop.shop_key
  showSmsProvider.value = isDoudian(shop)
  accId.value = null
  accForm.account_name = ''
  accForm.password = ''
  accForm.phone = ''
  accForm.smsMode = 'device'
  accForm.login_device_ids = []
  accForm.note = ''
  accForm.enabled = true
  accShow.value = true
  void loadDevices()
}

function openEditAccount(shop, acc) {
  accEditing.value = true
  accShopKey.value = shop.shop_key
  showSmsProvider.value = isDoudian(shop)
  accId.value = acc.id
  accForm.account_name = acc.account_name
  accForm.password = ''
  accForm.phone = acc.phone || acc.login_id || ''
  accForm.smsMode = acc.use_fnyunhao == null ? 'device' : acc.use_fnyunhao ? 'fnyunhao' : 'mysql'
  accForm.login_device_ids = [...(acc.login_device_ids || [])]
  accForm.note = acc.note || ''
  accForm.enabled = !!acc.enabled
  accShow.value = true
  void loadDevices()
}

async function onSaveAccount() {
  if (!accForm.account_name.trim()) {
    ElMessage.error('请填写账号')
    return
  }
  saving.value = true
  try {
    const body = {
      account_name: accForm.account_name,
      phone: accForm.phone,
      login_device_ids: accForm.login_device_ids,
      note: accForm.note,
      enabled: accForm.enabled,
    }
    // 编辑时留空不改密码；新建可空密码。
    // 跟随设备显式发送空值，允许撤销之前给子账号指定的接码来源。
    if (showSmsProvider.value) {
      body.use_fnyunhao = accForm.smsMode === 'device' ? null : accForm.smsMode === 'fnyunhao'
    }
    if (accForm.password) {
      body.password = accForm.password
    }
    if (accEditing.value) {
      await updateAccount(accId.value, body)
    } else {
      await createAccount(accShopKey.value, body)
    }
    ElMessage.success('已保存')
    accShow.value = false
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function onDeleteAccount(acc) {
  try {
    await ElMessageBox.confirm(`删除账号 ${acc.account_name}？`, '确认', {
      type: 'warning',
    })
    await deleteAccount(acc.id)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '删除失败')
  }
}

onMounted(load)
</script>

<style scoped>
.accounts {
  padding: 8px 24px 16px;
}
.accounts-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
</style>
