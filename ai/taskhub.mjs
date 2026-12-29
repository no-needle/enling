/** 本机开发用 MCP 服务。仅访问委托路由，草稿不连接调度接口，避免模型误下单。 */
import { readFileSync } from 'node:fs' // 读取本地技能目录和专用连接信息。
import { McpServer } from '@modelcontextprotocol/server' // SDK 管理工具发现和协议握手。
import { StdioServerTransport } from '@modelcontextprotocol/server/stdio' // 标准输出只传协议消息。
import { z } from 'zod' // 将参数约束同时用于工具说明和调用前校验。

const server = new McpServer({name:'enling', version:'0.1.0'})
const resources = {
  apps: ['job_name','display_name','enabled'],
  shops: ['name','channel','enabled'],
  devices: ['display_name','enabled','active_count'],
  'dispatch-tasks': ['task_id','job','status','created_at','matched_records','downstream_task_id','guidance']
}

// 不把服务端错误正文交给模型，其中可能有请求参数或凭据。
const reply = (value, isError=false) => ({
  isError, content:[{type:'text', text:JSON.stringify(value)}]
})
// 仅向专用路由传递委托。没有配置或网关不可用时不得回退到旧文件草稿。
async function gateway(path, body) {
  const {token,origin} = JSON.parse(readFileSync(process.argv[3],'utf8'))
  if (!token || !origin) throw new Error()
  const base = new URL(origin)
  if (base.protocol !== 'https:' && !(base.protocol === 'http:' &&
      ['127.0.0.1','localhost','[::1]'].includes(base.hostname))) throw new Error()
  return fetch(new URL('/api/agent/v1/'+path,base), {
    redirect:'error', signal:AbortSignal.timeout(8000),
    method:body?'POST':'GET', body:body?JSON.stringify(body):undefined,
    headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'}
  })
}
const refused = status => reply({status,error:status===401?'委托失效，请重新连接助手':'请检查权限、应用状态与参数'},true)

server.registerTool('catalog', {
  description:'汇总本地技能和网关启用情况及近期插件版本回执。', inputSchema:{}
}, async () => {
  const local=JSON.parse(readFileSync(process.argv[2], 'utf8'))
  // 不能把源码目录等同于企业安装状态。网关不可达时保留咨询能力，明确标记未知。
  const apps=new Map()
  try {
    for (let offset=0; ; offset+=30) {
      const res=await gateway('query/apps?offset='+offset)
      if (!res.ok) throw new Error()
      const page=await res.json()
      for (const app of page.items) apps.set(app.job_name,app)
      if (!page.items.length || offset+page.items.length>=page.total) break
    }
  } catch {
    return reply(local.map(item=>({...item,availability:'未核实'})))
  }
  return reply(local.map(item=>{
    const app=apps.get(item.app_id)
    const versions=app?.reported_versions || []
    const availability=!app?'未登记':!app.enabled?'已停用':!versions.length?'已启用，暂无版本回执':
      versions.includes(item.app_version)?'版本匹配':'版本不匹配'
    return {...item,availability}
  }))
})

server.registerTool('query', {
  description:'按本地用户权限查询 TaskHub 应用、店铺、设备或任务摘要。仅限单用户开发。',
  inputSchema:{resource:z.enum(Object.keys(resources)), offset:z.number().int().min(0).default(0),
    task_id:z.string().regex(/^[a-zA-Z0-9_-]{1,128}$/).optional().describe('按编号回查 dispatch-tasks。matched_records 是飞书命中条数，downstream_task_id 需另行查询')}
}, async ({resource,offset,task_id}) => {
  try {
    if (task_id && resource!=='dispatch-tasks') return reply('编号仅用于任务查询',true)
    const args = new URLSearchParams(task_id?{task_id}:{offset})
    const res = await gateway('query/'+resource+'?'+args)
    if (!res.ok) return refused(res.status)
    const data = await res.json()
    if (task_id && data.items[0]?.task_id!==task_id) return reply('回执编号不匹配',true)
    const items = data.items.map(row => Object.fromEntries(
      resources[resource].filter(k=>['string','number','boolean'].includes(typeof row[k]))
        .map(k=>[k,row[k]])))
    return reply({items,offset:data.offset,task_count:resource==='dispatch-tasks'?data.total:undefined,
      resource_count:data.total})
  } catch {
    return reply('无法读取本地配置或连接 TaskHub，请检查配置和服务。',true)
  }
})

server.registerTool('draft', {
  description:'保存本人网关草稿，不执行。本人在后台审批；商品准备需另选店铺并确认正式上架。',
  inputSchema:{task:z.discriminatedUnion('job',[
    z.strictObject({job:z.literal('feishu_prepare_product'),payload:z.strictObject({
      record_id:z.string().trim().regex(/^rec[A-Za-z0-9]+$/)})}),
    z.strictObject({job:z.literal('feishu_query_records'),payload:z.strictObject({
      filter:z.string().trim().min(1).max(2000)})})
  ])}
}, async ({task}) => {
  const catalog = JSON.parse(readFileSync(process.argv[2], 'utf8'))
  const skill=catalog.find(item=>item.app_id===task.job)
  if (!skill) return reply('本地未安装该技能',true)
  try {
    const res=await gateway('drafts?'+new URLSearchParams({app_version:skill.app_version,skill_version:skill.skill_version || ""}),task)
    if (!res.ok) return refused(res.status)
    const {draft_id,task_id,deduplicated}=await res.json()
    if (task_id) return reply({state:'submitted',submitted:true,draft_id,task_id})
    return reply({state:'draft',submitted:false,task,draft_id,deduplicated,
      next:task.job==='feishu_query_records'?'本人登录任务页选择「审批 AI 草稿」，核对后确认':'请本人在审批 AI 草稿中先预检商品，核对后再选择店铺和账号，确认后才会正式上架'})
  } catch {
    return reply('草稿保存结果未知，请检查连接。半小时内相同参数重试将复用草稿。',true)
  }
})
await server.connect(new StdioServerTransport())
