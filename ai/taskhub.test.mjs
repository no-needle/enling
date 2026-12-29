/** 使用真实 MCP 子进程和本地假网关，测试不得读取开发者的 .env。 */
import test from 'node:test' // 跟踪子进程并在测试后关闭网关。
import assert from 'node:assert/strict' // 核对工具输出与敏感信息过滤。
import { createServer } from 'node:http' // 回环地址模拟 TaskHub。
import { mkdtempSync,copyFileSync,writeFileSync,rmSync } from 'node:fs' // 临时工程隔离测试凭据。
import { Client } from '@modelcontextprotocol/client' // 模拟 DSH 的协议握手。
import { StdioClientTransport } from '@modelcontextprotocol/client/stdio' // 通过标准流调用真实服务。

test('工具发现、草稿、权限与字段过滤',async t=>{
  const dir=mkdtempSync(import.meta.dirname+'/test-local-')
  t.after(()=>rmSync(dir,{recursive:true,force:true}))
  const http=createServer((req,res)=>{
    if(req.headers.authorization !== 'Bearer fake'){
      res.writeHead(401).end()
      return
    }
    if(req.url==='/api/agent/v1/query/apps?offset=0'){
      res.end(JSON.stringify({items:[{job_name:'feishu_prepare_product',enabled:true,reported_versions:['1.0']}],total:1}))
      return
    }
    if(req.method==='POST' && req.url==='/api/agent/v1/drafts?app_version=1.0&skill_version=1.0'){
      res.end(JSON.stringify({draft_id:'example'}))
      return
    }
    if(req.method==='GET' && req.url==='/api/agent/v1/query/dispatch-tasks?task_id=test-01'){
      res.end(JSON.stringify({items:[{task_id:'test-01',status:'done',payload:{secret:'private'}}]}))
      return
    }
    if(req.method!=='GET'||req.headers.authorization!=='Bearer fake'||req.url!=='/api/agent/v1/query/shops?offset=0'){
      res.writeHead(403).end('private')
      return
    }
    res.end(JSON.stringify({items:[{name:'示例',accounts:['private']}]}))
  })
  await new Promise(resolve=>http.listen(0,'127.0.0.1',resolve))
  const client=new Client({name:'test',version:'1'})
  t.after(async()=>{await client.close();http.close()})
  const job='feishu_prepare_product'
  writeFileSync(dir+'/catalog.json',JSON.stringify([{app_id:job,app_version:'1.0',skill_version:'1.0'}]))
  writeFileSync(dir+'/connection.json',JSON.stringify({token:'fake',origin:'http://127.0.0.1:'+http.address().port}))
  const child=mkdtempSync(dir+'/ai-')
  copyFileSync(import.meta.dirname+'/taskhub.mjs',child+'/taskhub.mjs')
  await client.connect(new StdioClientTransport({command:process.execPath,args:[child+'/taskhub.mjs',dir+'/catalog.json',dir+'/connection.json']}))
  assert.equal((await client.listTools()).tools.length,3)
  const call=(name,args)=>client.callTool({name,arguments:args})
  const data=r=>JSON.parse(r.content[0].text)
  assert.equal(data(await call('catalog',{}))[0].app_id,job)
  assert.equal(data(await call('catalog',{}))[0].availability,'版本匹配')
  assert.deepEqual(data(await call('query',{resource:'shops'})).items,[{name:'示例'}])
  const detail=data(await call('query',{resource:'dispatch-tasks',task_id:'test-01'}))
  assert.deepEqual(detail.items,[{task_id:'test-01',status:'done'}])
  const denied=await call('query',{resource:'devices'})
  assert.equal(data(denied).status,403)
  assert.ok(!JSON.stringify(denied).includes('private'))
  assert.equal(data(await call('draft',{task:{job,payload:{record_id:'recExample'}}})).submitted,false)
  assert.ok((await call('draft',{task:{job,payload:{record_id:''}}})).isError)
})
