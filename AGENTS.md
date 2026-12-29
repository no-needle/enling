# AGENTS.md — 本仓库 Agent 编码规范

任何 Cursor / Agent 新窗口处理本仓库时，必须遵守本文。用户未另行声明前，默认按此执行。

## 语言

- 与用户沟通、代码注释、文档说明：一律使用**简体中文**
- 标识符（函数名、变量名、模块名）保持英文，与现有代码一致

## 写代码时必须加「讲解型注释」

本仓库同时承担**可运行客户端**和**学习/逆向复现说明**两种目的。新增或修改业务代码时，不能只写“能跑的实现”，必须让后来者看懂：

1. **为什么这么做**（动机、对齐前端/抓包的原因）
2. **涉及什么知识点**（协议、加密、HTTP、Cookie、CLI 约定等）
3. **用到的库各自干什么**（第三方库 + 标准库都要写清）

### 必须注释的位置

| 位置 | 要求 |
|------|------|
| 模块顶部 docstring | 说明本文件职责、关键设计决策、相关知识点速览 |
| `import` 区 | 每个**第三方库**和**标准库（原生库）**都要简短说明用途；不要只留光秃秃的 `import os` |
| 关键算法 / 协议步骤 | 如 AES 填充、RSA 拼接、`access-referer`、表单字段，逐步解释 |
| 非显而易见的分支 / 返回值 | 如退出码 0/1、stderr vs stdout、SystemExit、Session 存 Cookie |

### 注释写法要求

- 用简体中文，完整句子，避免无信息量的注释（例如「导入 os」「赋值」）
- 讲清「用法」：常用 API 一句话 + 在本项目中的具体用法
- 讲清「取舍」：为什么选 A 而不是 B（例如为何用 Session 而不是单次 `requests.post`）
- 对齐外部行为时，注明来源（前端脚本、抓包字段、回退密钥等）

### 示例（标准库）

```python
# os：读环境变量。常用 API：
#   os.getenv("KEY")           → 没有则返回 None
#   os.getenv("KEY", "默认")   → 没有则返回默认值
import os

# sys：和当前 Python 进程打交道。
#   sys.stderr  → 错误输出（与 stdout 分流）
#   SystemExit  → 把 main() 返回码变成进程退出码
import sys
```

### 示例（第三方库）

```python
# requests：同步 HTTP 客户端；Session 自动保存/携带登录 Cookie。
import requests

# python-dotenv：把 .env 加载进 os.environ，凭据不进代码仓库。
from dotenv import load_dotenv
```

## 第三方库与标准库说明清单

写依赖或改 `requirements.txt` / README 时，同步维护「库 → 用途」说明。当前项目约定：

### 第三方

| 库 | 作用 |
|----|------|
| `requests` | HTTP；`Session` 管 Cookie；`common.jfbym` 调云码；`common.fnyunhao` 查短信 |
| `cryptography` | AES 密码、RSA `access-referer` |
| `python-dotenv` | 加载 `.env` |
| `pytest` | 单元测试 |
| `responses` | mock HTTP，单测不打外网 |
| `pymysql` | MySQL；公共 `common.db` 包 |
| `redis` | 恩零 Server 的任务事件通知和领单唤醒 |
| `numpy` / `opencv-python-headless` | 本地双缺口滑块图像匹配（`common.captcha`） |
| `PyJWT` | 恩零管理端登录 `access_token`（HS256） |
| `fastapi` / `uvicorn` | `taskhub_server` 双队列网关 + JWT/RBAC + WebSocket |

### 标准库

| 库 | 作用 |
|----|------|
| `os` | `getenv` 读配置 |
| `sys` | stderr / 退出码 |
| `base64` | 密文与公钥文本编解码 |
| `random` / `string` | nonce |
| `time` | 毫秒时间戳（对齐 `Date.now()`） |
| `urllib.parse` | `urljoin` 拼 URL |
| `typing` | 类型标注 |
| `zipfile` | 解压飞书素材 zip |
| `logging` | 应用运行日志（见 `common.runlog`） |

新增库时：在**导入处注释** + **README 或本文件表格**至少更新一处。

## 安全与凭据

- 禁止把真实账号、密码、`deviceId`、完整 token 提交进仓库
- 凭据分层：仓库根 `.env` **只写公共**（`FEISHU_*` 含 `FEISHU_WEBHOOK_*` / `MYSQL_*` / `JFBYM_*` / `FNYUNHAO_*` / `TASKHUB_*`）；业务写到 `config/bianjie/.env`、`config/doudian/.env` 等。统一用 `common.envload.load_envs("包名")` 加载（先根后包）。禁止把真实 Webhook URL / 云码 / 蜂鸟 token 提交进仓库。
- 仓库只提交 `*.env.example`；各层 `.env` 均 gitignore
- 日志/CLI 输出中的 token 必须脱敏（前后缀），禁止整段 JWT 打印

## 浏览器反调试（Paused in debugger）

在浏览器打开 `waai.ecbis.cn` 并开 DevTools 时，站点可能每约 2 秒执行动态 `debugger`。

- **优先**：URL 加 `?debug=off`（也可用 `false` / `0`），刷新后再开 F12。详见 `README.md`「如何避免浏览器自动进入 debugger」。
- 辅助：Ctrl+F8 停用断点，F8 继续；仍循环则 Sources 右键 Never pause here。
- Python 客户端调 API **不受**该反调试影响；仅浏览器抓包/看脚本时需要处理。
- Agent 若用浏览器自动化打开该站，默认带上 `debug=off`，避免会话卡在 debugger。

## 公共方法：先搜复用，增改须征得同意

适用范围：`common/` 下任意模块，以及业务包内被多处复用的公共层（例如 `platforms/doudian/publish/product.py`、`platforms/doudian/publish/sign.py`、`*/browser/auth.py` 等「可被 applications / 其它模块直接 import」的 API）。纯任务编排、单次脚本、仅本文件私有的 `_` 辅助函数不在此列。

1. **开发应用 / 新功能前**：先检索是否已有同职责公共方法（按包名、关键词、调用方搜），能复用则复用；禁止再写一套功能相近的平行实现。
2. **新增或修改公共方法前**：必须先征得用户同意，再动手改代码。提案时说清楚：
   - 要动哪些文件 / 函数（新增 vs 修改）
   - 为什么现有公共能力不够用（已搜过什么、差在哪）
   - 拟议签名与调用方影响（谁会 import、是否破坏兼容）
3. **未获同意**：只在业务 / `applications` 侧做局部实现，或停下来等回复；不得擅自扩大公共 API 面。

## 采集结果统一入库（硬性要求）

所有平台新增或改造的数据采集流程（含快手小店、边界 BI、抖音千川）必须先将采集结果写入统一 MySQL 采集库，再由独立下游任务读取。不得只返回任务输出、只写本地文件或直接写飞书来代替入库。此规则适用于采集结果，不改变调度、登录会话等其他业务数据的存储方式。

1. **统一库和接口**。开发前先读[采集库接入说明](common/collection/README.md)和[建表 SQL](common/collection/sql/schema.sql)。复用 `common.db.MysqlClient`，库名取根 `.env` 的 `MYSQL_COLLECTION_DATABASE`（推荐 `taskhub_data`）。采集明细必须通过 `common.collection.repository.save_records` 写入 `collect_data`，禁止按平台另建结果表或重复实现仓储。新流程缺少库名时明确报错。仅保留快手未配置时已有的旧表兼容路径，已配置后连接失败不得静默切回旧库。
2. **一条业务记录一行**。`data` 直接保存 JSON 对象或数组，禁止二次序列化或把整页独立记录打包成一行。明确 `platform`、`data_type`、`scope_key`、`business_date` 和稳定的 `business_key`。不同店铺、租户或筛选范围必须隔离。长编号用字符串，禁止将账号密码、令牌、Cookie 或整份任务参数写入采集库。
3. **批次和分片防重**。每轮创建独立的 `collect_batches` 批次，单页也要有 `collect_parts` 回执。同轮分片重试必须复用 `batch_id` 和 `part_key`。明细、分片回执和计数在同一事务提交，异常回滚。跨页业务键重复必须报错，禁止忽略冲突或覆盖历史批次。
4. **完整后再读取**。所有分片成功并核对预期条数后才能标记 `complete`。下游快照通过 `read_latest` 读取 `collect_latest`，失败或未完成的批次不得覆盖旧快照。完整空批次必须覆盖对应日期旧结果。增量采集使用 `incremental`，不得当作完整快照。
5. **下游写入防重**。飞书等外部同步使用 `collect_sync_records`，按目标类型、目标编号和业务键去重。新增前先提交占位，结果未知时先回查目标，禁止盲目重复新增。
6. **字段登记**。每个采集来源上线前必须在 `collect_schemas` 登记平台、数据类型、版本和 JSON Schema，逐字段注明类型、中文含义和必填性。结构变更新增版本，保留历史定义，写入时显式传入匹配的 `schema_version`。
7. **交付验证**。必须补测重复执行、跨分片重复、失败回滚、空快照和范围隔离。涉及外部同步时还要验证回执丢失后的重试。公共接口能力不足时，按上节要求先确认再扩展。

## 项目结构约定

```text
platforms/bianjie/               # 业务库：边界BI（docs/ + session/ device/）
platforms/doudian/               # 业务库：抖店（docs/；公共 browser.auth=ensure_login/switch_shop；上架 publish/）
platforms/kwaixiaodian/          # 业务库：快手小店 SYT（docs/ + session/）
platforms/tmall/                 # 业务库：天猫/千牛（docs/ + session/）
applications/          # 独立业务应用
taskhub_sdk/           # 发现应用、选择运行版本与执行任务
common/                # 公共能力命名空间
  collection/          # 所有平台统一采集入库、分片防重和完整快照读取
  feishu/              # 飞书鉴权 + 多维表 + 素材下载
  browser/             # Cookie/CDP/网络监听
  db/                  # MySQL
  jfbym/               # 云码图像验证码识别（JFBYM_TOKEN）
  captcha/             # 图形验证码：本地双缺口 + 腾讯滑块云码双图/单图（对齐抖店 human_gate）
  sms/                 # 短信验证码接码轮询（MYSQL_* / SMS_*；多平台登录共用）
  fnyunhao/            # 蜂鸟云号 HTTP 接码（FNYUNHAO_TOKEN；只取最新一条短信）
  taskhub/             # 任务队列网关客户端
scheduler/             # 按设备领单 → taskhub_sdk 选择运行入口 → ack
taskhub_server/        # FastAPI 双队列网关；生产 MySQL/Redis，测试 SQLite
web/taskhub-admin/     # 调度管理前端（Vue3；开发代理到 taskhub_server）
tests/
docs/风控说明.md
runtime/bianjie/.bianjie_session.json          # 登录 Cookie，gitignore
runtime/bianjie/.bianjie_devices.json          # deviceId 设备库，gitignore
runtime/doudian/.doudian_session.json          # 抖店 Cookie，gitignore
runtime/kwaixiaodian/.kwaixiaodian_session.json  # 快手小店 Cookie，gitignore
runtime/tmall/.tmall_session.json              # 天猫 Cookie，gitignore
```

- **分层**：业务库统一在 `platforms/`；公共能力进 `common.*`；可调度任务进 `applications/`，执行入口统一为 `taskhub_sdk`。任务**一键运行**约定：唯一入参为一个 JSON（`applications/<应用名>/jobs/*.json`），`python -m taskhub_sdk run path/to/job.json`；调度器消费同形消息（多 `task_id` / `device_id`）。公共 API 增改见上文「公共方法」节。
- **设备调度 vs 业务 once**：本机常驻用 `python -m scheduler`（根 `.env` 的 `DEVICE_ID` + `TASKHUB_*`），`GET /dispatch/next` 按设备拉 `{job,payload}` 再 `run_job`。业务脚本（如 `doudian_publish`）默认 `mode=once`；`mode=loop` 只兼容旧商品队列（channel+shop），勿当作多脚本调度。
- **CDP 默认**：任务未写 `cdp_url` 时用 `common.defaults.resolve_cdp_url`（`CHROME_CDP` → 各业务 `*_CHROME_CDP` → `http://127.0.0.1:9222`）。
- **自动化浏览器（单一 profile + 同 CDP，硬性规定）**：
  - **运行期**所有浏览器操作必须走仓库根 `.chrome_automation_profile`（`common.browser.automation_user_data_dir`；可用 `CHROME_USER_DATA_DIR` 覆盖）。禁止再为抖店/蜂鸟等各开一套专属目录。旧名（如 `.doudian_chrome_profile`）若仍在且新目录不存在，启动时会尝试改名迁过去。
  - 自动化 Chrome **必须**暴露统一 CDP（`CHROME_CDP` / 业务 `*_CHROME_CDP`，默认 `http://127.0.0.1:9222`）。抖店 `DoudianPublishBrowser` 启动即带 `--remote-debugging-port`；蜂鸟换票等用 `ensure_automation_chrome_cdp` + `connect_over_cdp` **附着同一进程**开新标签，禁止再起第二份抢同一 `user-data-dir`。
  - 仅「从日常 Chrome **拷贝**登录态 / 一次性 Cookie 同步」可读日常 User Data；**运行期操作窗**不得落日常目录。
  - **暂留例外**：拼多多多账号 `.chrome_profiles/<账号>`；本轮不迁入单一 automation profile。
- **抖店上架顺序**：先同步日常 Chrome `Default` 登录态到 `.chrome_automation_profile`，再 `DoudianPublishBrowser` 打开（含 CDP 口；Chrome 禁止默认目录 DevTools）→ 等人登录（若 Cookie 有效会很快过）→ 补属性/规格/素材 → 同窗采签提交。日常 Chrome 须先完全退出。可用 `ensure_login=false` / `--skip-login` 跳过登录等待。
- **蜂鸟换票与抖店同窗**：`ensure_token` / CDP 登录页附着上述自动化 CDP；抖店已开窗时在同一 Chrome 内新开蜂鸟标签，不另起 profile。
- **抖店上架入参**：`payload.task_params` = 队列商品字段；素材路径与 `规格模板_list` 用时从压缩包/飞书关联表补齐，不必预写。`record_id` 仅作兼容（从飞书拉单）。
- **运行日志**：`taskhub_sdk.registry.run_job` 自动 `common.runlog.ensure_run_log`；文件在 `logs/{job}/`，默认保留 48h（`APP_LOG_RETENTION_HOURS`）。写应用时关键步骤用 `get_logger(JOB_NAME).info("步骤:…")`，勿把 token/整包凭据打进日志。
- **验证码识别**：图像类走公共包 `common.jfbym`（云码 https://www.jfbym.com，根 `.env` 的 `JFBYM_TOKEN`）。腾讯/蜂鸟滑块与抖店一致：`solve_tencent_slider_with_jfbym` 优先双图 `22222`，失败再单图 `20225`（不传 `extra`）+ 本地纠偏。抖店上架页 `human_gate` 同约定。
- **短信接码**：登录发码后查库抽码走公共包 `common.sms`（`wait_sms_code` / `extract_sms_code`；根 `.env` 的 `MYSQL_*` + 可选 `SMS_*`）。各业务（抖店等）不要再各自复制轮询逻辑；`doudian.browser.sms_code` 仅为兼容再导出。
- **蜂鸟云号接码**：HTTP 查短信走公共包 `common.fnyunhao`（`wait_sms_code` / `fetch_latest_sms`；根 `.env` 的 `FNYUNHAO_TOKEN` 或本地 `.fnyunhao_token`）；只取最新一条；抽码复用 `common.sms.extract_sms_code`。Token 失效（`50004`）用 `ensure_token()`：`ensure_automation_chrome_cdp` → 同窗 CDP → **云码双缺口过腾讯滑块**（对齐抖店；失败回退本地）→ `common.sms` 抽登录短信（默认 `19179655345`）→ `web/login` 换票落盘。与 MySQL 业务接码并列，不替换默认登录接码源。
- 登录接口字段、加密参数必须与前端/抓包对齐，不要擅自“优化”算法模式（例如把 ECB 改成 GCM）
- deviceId 按 `(machine, browser)` 落库；解析顺序：`BIANJIE_DEVICE_ID` > 设备库 > **自动采集并落库**（`ensure_device_id`，登录前执行）
- 改协议相关逻辑时，优先补/改单测，再改实现
- Session / 设备库含敏感标识：只写本地、不进仓库、日志里脱敏
- 风控与规避：见 `docs/风控说明.md`；优先 Session 复用、稳定 deviceId、biplugs 默认间隔 1s；`100013`/`9901` 不靠客户端硬刚
- 词根全量循环 / 写飞书表：未完成前不要在业务里假定已接通

## 上架应用降级管理

- 添加和编辑应用时只允许 `doudian_publish`、`pdd_publish`、`tmall_publish` 配置降级开关。开启后才显示店铺降级入口，按应用和同渠道店铺 ID 隔离，关闭时保留选择。拼多多、天猫目前只保存配置，不改变提交流程。
- 网关状态复用 `hub_settings`。禁止把动态模式写入任务快照、应用默认参数或店铺通用属性。已配置网关时不得静默回退到本机。
- 抖店管理页、CLI、自动上报共用渠道设置逻辑。切换仅影响后续选路，不能清理回执、重发商品或跳过验证。平台要求验证、禁止发布、提交结果未知时停止自动重提。
- 改动须覆盖跨设备读写、同名跨渠道隔离、权限、批量原子性、解除降级后回执保留。操作、升级和离线兼容详见 [抖店上架流程](platforms/doudian/docs/PUBLISH_FLOW.md)。

## 拼多多（pdd）

- **动 pdd 之前先读 `platforms/pdd/docs/README.md`**（完整接口手册，1184 行：157 字段分组、抓包对照、全链路实测）；赶时间就只看 `platforms/pdd/docs/AGENT-INTERFACE.md`（浓缩速查）
- 错误码权威定义在 `platforms/pdd/publish/commit.py` 的 `ERROR_HINTS`（最全）和 `applications/pdd_publish/src/pipeline.py` 的 `ERROR_HINTS`（编排层用）
- 详情图**不在** `goodsCommit/action/edit` 的 157 个字段里，必须走 `platforms/pdd/decorate.py` 的 `decoration/commit/save` 单独提交
- **类目和属性已改走线上实时接口**，本地映射表只做兜底，详见 `platforms/pdd/docs/CATALOG-ATTR-ONLINE.md`：
  - 类目名 → `cat_id`：`platforms/pdd/category_online.py`（`cat1List` + `categories?parentId=` 逐级下钻）
  - 属性 → `goods_properties`：`platforms/pdd/attr.py`（`draco-ms/mms/template/mall`）
  - `platforms/pdd/data/category_map.json` / `property_map.json` 已降级，不要当主路径

## Git 推送 / 拉取（触发词启动，不得手敲 git 命令）

用户说 **「git 推送」/「推送」/「推一下」** 或 **「git 拉取」/「拉取」/「拉一下」/「拉最新代码」**
时，直接运行对应脚本，不要自己拼 `git add` / `commit` / `push` / `merge` 序列。

### 拉取

```bash
python scripts/git_pull.py
```

固定顺序：备份分支 → stash（含未跟踪）→ fetch → merge **`-X ours`** → stash pop（冲突取 `--theirs`）。
两处都保证**冲突以本地为准**。`--dry-run` 只看差多少不动工作区。

### 推送（两段式，描述必须每次重新总结）

```bash
# ① 读改动摘要（JSON：changed / untracked / excluded / unpushed_commits / suggestion）
python scripts/git_push.py --summary --json

# ② 读完摘要，自己写一条中文描述，再提交推送
python scripts/git_push.py -m "feat(pdd): auto_run 编排入口 + 素材分流与规格登记"
```

**硬性要求**：

- **描述由 Agent 读改动后重新总结，不许复用上一次的文案**，也不许写 `update` / `fix bug` 这类空话。
- 摘要里的 `suggestion` 只是「改哪个目录、改几个文件」的草稿，要补成有信息量的中文句子：
  `<type>(<scope>): <做了什么> + <为什么>`
  `type` 取 `feat` / `fix` / `refactor` / `docs` / `chore`；`scope` 用顶层包名（`pdd` / `douian` / `tmall` / `taskhub` / `web` 等）。
- 推送前脚本会自动 fetch，**落后就自动拉取**（同样冲突取本地），不要绕过它直接 `git push`。
- 摘要里 `excluded` 非空时要在回复里说明哪些文件被挡掉（`*.bak` / `*.db` / `.tmp/` / `logs/` / `.chrome_profiles/` / `*_session.json` / `.env`），需要提交就用 `--include '模式'` 显式放开。

### 禁止事项

- 不建 merge commit 式的 `git pull`（会把本地改动卷进去），一律走 `scripts/git_pull.py`。
- 不用 `git push --force`（除非用户明确要求，且要先说明会覆盖远端哪些提交）。
- 不把 `.env`、`*_session.json`、`hub.db*`、`.tmp/`、`.chrome_profiles/` 提交进仓库。

## 沟通

- 回复用户用简体中文，直接、简洁
- 完成功能后说明怎么跑（安装、根 `.env` + 业务包 `.env`、`python -m bianjie`），不要只丢代码不给用法
