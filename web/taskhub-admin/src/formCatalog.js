/** Vue 的浅引用只在完整目录刷新时更新。旧网关没有表单声明时沿用原有选项。 */
import { shallowRef } from 'vue'

// 旧版兼容数据集中在此，不与新版目录合并，避免已撤销的能力重新出现。
const channels = { doudian_publish: '抖音', pdd_publish: '拼多多', tmall_publish: '天猫' }
const prepare = 'feishu_prepare_product'
const legacy = {
  prepare, downgrade_channels: channels, live_downgrade: ['doudian_publish'],
  jobs: {
    ...Object.fromEntries(Object.entries(channels).map(([job, name]) =>
      [job, { publish: true, channels: [name], prepare }])),
    feishu_query_records: { split_key: 'record_id' },
    feishu_link_split: { hide_workflow_name: true },
    kwaixiaodian_video_collect: { managed_children: true, channels: ['快手', '快手小店'],
      hint: '选择快手店铺和员工账号。仅采集请把 sync_video 和 check_delivery 都设为 false。' },
    kwaixiaodian_video_page: { page: true },
    feishu_kwai_video_sync: { no_account: true, channels: ['快手', '快手小店'] },
    feishu_kwai_delivery_check: { no_account: true, channels: ['快手', '快手小店'] },
  },
}

export const formCatalog = shallowRef(legacy)

export function refreshCatalog(data) {
  formCatalog.value = data?.jobs && data.prepare && data.downgrade_channels && Array.isArray(data.live_downgrade)
    ? data : legacy
}

export function jobForm(job) {
  const jobs = formCatalog.value.jobs
  return Object.hasOwn(jobs, job) ? jobs[job] : {}
}

// 原始 JSON 是唯一数据源。遇到未完成的编辑或无法无损往返的大整数，禁止快捷控件重写。
export function parseFields(text) {
  try {
    const data = JSON.parse(text || '{}', (_, value) => {
      if (typeof value === 'number' && (!Number.isFinite(value) ||
          (Number.isInteger(value) && !Number.isSafeInteger(value)))) throw new RangeError()
      return value
    })
    return data && typeof data === 'object' && !Array.isArray(data) ? data : null
  } catch {
    return null
  }
}

export function editField(text, key, value) {
  const data = parseFields(text)
  if (!data) return text
  if (value === '' || value == null) delete data[key]
  else data[key] = value
  return JSON.stringify(data, null, 2)
}
