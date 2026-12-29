/** 升级预检。检查官方 CLI 合成后的 Web 会话预设，配置漂移时拒绝携带委托启动。 */
import { readFileSync } from 'node:fs' // 从标准输入读取合成结果，避免把可能敏感的配置写入日志。
import { isDeepStrictEqual } from 'node:util' // 逐字段比对插件参数和工具白名单，不能仅看插件名称。
import { parseDocument } from 'yaml' // CLI 输出 YAML。解析期间不执行官方配置中的表达式。

try {
  const doc = parseDocument(readFileSync(0,'utf8'))
  if (doc.errors.length) throw new Error()
  const expected = JSON.parse(readFileSync(process.argv[2],'utf8'))[0].config
  const active = []
  function visit(entries) {
    for (const item of entries) {
      if (item.disabled === true) continue
      if (item.name === '@deepseek-ai/dsh-agent-preset') active.push(item.config)
      if (item.group && Array.isArray(item.config)) visit(item.config)
    }
  }
  visit(doc.toJS({maxAliasCount:100}))
  if (!isDeepStrictEqual(active,[expected])) throw new Error()
} catch {
  console.error('DSH 会话预设与恩零白名单不一致，请检查版本及本地配置。')
  process.exitCode = 1
}
