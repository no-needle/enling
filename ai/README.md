# 恩零 DSH 个人工作区

## 配置和使用

1. 更新并重启 TaskHub 网关与管理后台。数据库初始化会建立 agent_drafts 和 agent_approvals，已有 SQLite、MySQL 部署升级前先备份。网关须使用非默认的 TASKHUB_JWT_SECRET，修改签名密钥会使原登录失效。助手端根 .env 中设置 TASKHUB_AI_URL 为网关源地址，例如 http://127.0.0.1:8000。远程连接使用 HTTPS，不带 /api。旧 TASKHUB_AI_JWT 不再读取。
2. 在 Windows x64 工程根目录安装依赖。首次安装或锁文件变化后运行 `npm.cmd ci --prefix ai --ignore-scripts`。
3. 用具备 dispatch:read 和 dispatch:write 的个人账号登录后台，在任务页点「复制助手委托」。使用 HTTPS 或 localhost，浏览器须允许写剪贴板。
4. 运行 `python -m scripts.start_dsh`。将委托粘贴到不回显的终端提示中，随后清空剪贴板。不要粘贴到聊天框。委托有效期 30 分钟，可在启动终端输入 r 并回车，粘贴同一账号的新委托续期。每个账号仅最新签发的委托有效。输入 x 会请求网关撤销并断开本机连接，若撤销未确认，可重新签发使旧委托失效。没有网关时可离线查阅本地技能。模型凭据在本机 DSH 页面配置。
5. 在自动打开的页面选择标准会话，按需选择打印出的临时目录。用 Ctrl+C 退出。每位用户独立部署启动器和系统账户，禁止多人共用 DSH 或对外开放。工具白名单约束模型，不能替代操作系统隔离。

## 审批与回执

- catalog 对照本地技能、网关应用及最近插件回执。没有版本回执时不能推断内置 Worker 是否在线。支持保存草稿的应用仍由服务端显式登记。
- query 按当前用户的 app:read、shop:read、device:read、dispatch:read 实时检查。每页最多 30 条。任务查询用 task_id 获取单条摘要，matched_records 是成功飞书回执中的条数，缺少该字段表示未知。准备节点完成后继续查询 downstream_task_id。
- draft 通过专用委托保存到网关，不能下单。本人在任务页点「审批 AI 草稿」并预览。飞书筛选可能命中全表。商品准备只支持接续抖店正式上架，需要 shop:read。点击「读取商品并预检」，待 Worker 完成后刷新。核对商品、规格价格范围及飞书原表素材，选择匹配的抖店及账号后明确确认。正式准备会再次读取，内容变化将阻止下游生成。通过后会自动正式发布，切勿用于试跑。
- 同一网关、用户、应用和首尾去空格后的相同参数在创建起 30 分钟内复用草稿或任务。期间无法重复创建相同操作，包括同一商品再选其他店铺。超时后重新创建前先核对旧任务。同一审批目标可按原编号查回执，切换店铺或账号重放将被拒绝，未提交的过期草稿在后续创建时清理。
- 提交结果未知时点击「重新查询回执」或再次预览原编号。网关明确拒绝后可在有效期内修正配置再确认。备用命令 `python -m scripts.confirm_draft 草稿编号` 仅审批本人筛选任务，使用管理端 JWT。旧本地文件草稿不再接受，升级前先在原网关核对 AI-草稿编号，避免重复提交。
- 当前仅支持同一网关内的个人身份归属，不提供多企业租户或主管代审。业务范围沿用现有 RBAC。历史本地工作区不自动删除，新的临时连接及工作区正常退出时清理。异常终止需要检查残留，已提交回执长期保留。

## 升级与异常处理

- 旧草稿缺少可信预检和版本信息，无法继续审批。升级前核对原工作流。已经入队的旧版 AI 准备任务缺少快照时将停止派生；已生成的上架任务请在升级前人工核对。
- 发布防重按商品和店铺跨用户检查。已生成正式下游、回执缺失或状态不明时，请按原任务核对，不要重复下发。只有明确准备失败且尚未派生下游的流程可重新建单；同参数草稿仍有 30 分钟复用窗口。
- 应用有插件版本回执时，审批和领单需要匹配版本。无插件回执的内置应用没有运行版本证明。请勿将插件在线状态视为商品校验结果。
- 任务失败时 query 的 guidance 是安全提示，不代表已处理。未经人工核对不得自动重发。
- Python 标准库 hashlib 计算目录标识和商品摘要，decimal 比较规格价格，threading 监听续期，requests 验证网关身份。

## 依赖和升级

官方 @deepseek-ai/dsh 提供 Web 和预设，node-win-x64 提供独立运行时。@modelcontextprotocol/server 和 client 用于标准流服务与测试，zod 校验输入，yaml 解析官方合成配置。Node 内置 fs、util 处理文件与配置比对，http、test、assert 模拟网关并断言。
Python 启动脚本用 getpass、tempfile、os、pathlib、subprocess 管理委托、临时目录和进程，json、zipfile 读取技能包。确认脚本用 sys、re、urllib.parse 校验终端与网关，python-dotenv 读配置，requests 调用审批。网关用 PyJWT 校验委托，uuid 生成编号，time 核对期限。

升级时锁定 ai/package.json 和 package-lock.json，启动器会检查实际合成的会话预设。预检失败请恢复上一版两个文件并重新安装，禁止跳过校验。在线会话按网关地址及已验证的用户编号分目录，离线会话仅在本次启动内保留。旧 business-home 不自动迁移。

```powershell
ai/node_modules/node-win-x64/bin/node.exe --test ai/taskhub.test.mjs
python -m pytest -q tests/test_app_skill_bundle.py tests/test_feishu_preparation_dispatch.py
```

## 审批追溯与重试

升级网关时先备份数据库，确认已初始化 agent_operations 和 agent_events。旧版未记录的历史事件不会自动补齐。本人用后台登录态请求 `GET /api/admin/ai-drafts/{draft_id}/events`，按顺序查看草稿生成、预检发起、审批确认和下游任务创建。任务最终结果用返回的 task_id 查询。下次保存草稿时清理过期未提交的原文，保留过期事件。已确认的审批和防重记录继续保存。

正式上架开始后禁止直接重新入队或立即重跑。执行租约超时时先到平台核对实际结果，避免重复发布。只有准备阶段明确失败且没有生成下游任务时，才可重新生成草稿、预检并审批。店铺或绑定账号停用时暂停领单，恢复前请核实仍需执行的任务。
