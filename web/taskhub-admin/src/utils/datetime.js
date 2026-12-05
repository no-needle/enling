/**
 * 管理端时间展示约定。
 *
 * 后端 / SQLite 存的是 UTC（ISO 字符串带 Z，或 Unix 秒）。
 * 界面统一按「北京时间 Asia/Shanghai（UTC+8）」格式化，避免浏览器本地时区不一致时看起来「差 8 小时」。
 */

/** 展示用时区：中国业务默认北京时间 */
export const DISPLAY_TIME_ZONE = 'Asia/Shanghai'

/**
 * 把 ISO 字符串或可被 Date 解析的值格式化为北京时间。
 * 例：2026-12-05T08:50:43.804669Z → 2026-12-05 16:50:43
 */
export function formatDateTime(value, fallback = '—') {
  if (value == null || value === '') return fallback
  const d = value instanceof Date ? value : new Date(value)
  if (Number.isNaN(d.getTime())) return String(value)
  // 显式 Asia/Shanghai，避免跟浏览器系统时区走偏；再压成 yyyy-MM-dd HH:mm:ss
  const raw = d.toLocaleString('zh-CN', {
    timeZone: DISPLAY_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
  // zh-CN 常见为 2026/12/05 16:50:43 或带逗号；统一成连字符日期
  return raw.replace(/\//g, '-').replace(/,/g, '').replace(/\s+/g, ' ').trim()
}

/** Unix 秒（调度执行开始/结束）→ 北京时间文案 */
export function formatUnixSeconds(value, fallback = '—') {
  if (value == null || value === '') return fallback
  return formatDateTime(Number(value) * 1000, fallback)
}
