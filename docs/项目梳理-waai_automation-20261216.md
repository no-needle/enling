# waai_automation 项目梳理

> 梳理日期：2026-12-16  
> 仓库：`no-needle/waai_automation`（本地目录 `C:\Users\A\work\waai_automation`），分支 `main`，当前 HEAD `419d007`  
> 依据：仓库 README、AGENTS、docs 与各业务包文档/源码目录核对；pytest 可收集 286 项测试（本次只做梳理，未跑全量测试）

---

## 1. 一句话定位

**TaskHub 多平台电商自动化上架系统**：把飞书多维表里的商品资料、管理后台配置和设备调度串成一条任务链，由部署在 Windows 机器上的 Worker 领取任务，自动完成抖店 / 天猫 / 拼多多三个平台的商品发布，并把结果回写飞书或业务 MySQL；另带边界 BI 查询、快手小店数据查询等运营辅助能力。

- Server、管理前端、数据库跑在 Docker Compose（生产入口 `https://taskhub.waai.space/`）。
- 实际业务执行在独立 Windows Worker：一个设备一个常驻 `scheduler`，启动浏览器 / 调平台接口。
- 业务代码以 Python 为主（requests、Playwright/CDP、pymysql、redis），管理前端是 Vue 3 + Element Plus + Vite。

---

## 2. 总体架构

```text
飞书多维表 / 飞书工作流
        │  商品资料、建任务、回写状态/商品ID
        ▼
┌─────────────────────────── TaskHub Server（FastAPI，Docker）───────────────────────────┐
│  /dispatch/* 设备调度队列    /tasks/* 旧渠道兼容队列    /api/admin/* 管理接口             │
│  JWT 登录 + RBAC 权限    WebSocket 任务事件    更新协调    可选 MeshCentral 远程桌面      │
│  MySQL 调度库（状态主存储） + Redis Pub/Sub（通知与领单唤醒，断线仍可回库查）               │
└──────────────────────────────────────────────────────────────────────────────────────────┘
        ▲ HTTP 长轮询 / 心跳 / 租约续期 / ack                  ▲ 同源 API + WS
        │                                                        │
┌──── Windows Worker ───────────────────────────────┐   ┌──── Web 管理后台（Vue3）────┐
│ python -m scheduler（每设备一个）                   │   │ 总览 / 应用 / 设备 / 店铺     │
│  领取 job+payload → 子进程 apps.run_job → ack       │   │ 任务 / 渠道队列 / 日志        │
│  apps: feishu_prepare_product / doudian_publish /   │   │ 用户 / 角色权限               │
│        tmall_publish / pdd_publish                  │   └──────────────────────────────┘
│  业务库：doudian/ tmall/ pdd/ common/               │
│  本机：自动化 Chrome profile、Session、素材、日志     │
└─────────────────────────────────────────────────────┘
        │ 平台 HTTP / 浏览器操作 / 图片上传
        ▼
抖店商家后台 · 天猫千牛 · 拼多多商家后台 · 业务 MySQL · 飞书回写
```

部署与网络：Docker Compose 跑 Server/Web/可选 MySQL/Redis 及宿主机更新代理；外层 Nginx 负责域名、WebSocket Upgrade 和内网穿透；生产 Worker 通过 HTTPS 访问同一入口。管理后台与飞书工作流都经该入口操作任务。

---

## 3. 一次商品上架任务怎么走

1. 运营在飞书填商品资料（标题、完整类目、品牌、运费、属性模板、规格模板、素材压缩包引用、规格明细等）。
2. 在 TaskHub 管理后台或飞书工作流里建任务：选应用（如 `doudian_publish`）、店铺/子账号、候选设备、执行时间（立即 / 定点 / Cron）、payload；可配置「先飞书准备，成功后生成上架任务」。
3. Server 把任务写入 MySQL 调度库；Redis 通知/唤醒等待中的 Worker。后台关闭后已入库任务照常调度。
4. 每台 Worker 用自己的 `DEVICE_ID` 轮询领单（`GET /dispatch/next`），按设备、账号可用设备、时间、优先级、并发与维护状态取任务；执行中续租（`/dispatch/renew`），完成后确认（`/dispatch/ack`），过期租约回收。
5. 上游 `feishu_prepare_product` 查询飞书并拼装标准商品参数，成功结果通过 `result_key` / `target_key` 协议交给下游；下游发布 Worker 此时才下载解压素材、上传图片、组装属性规格、保存草稿或正式提交。
6. 平台受理得到商品 ID 后，按开关回写飞书（上架状态、商品 ID、链接、上架时间、备注）；抖店/天猫正式成功还可写业务 MySQL。飞书回写、MySQL 落库、TaskHub ack 是三个独立结果，排查时先确认平台是否已返回商品 ID，再决定补回写还是重提交。
7. 运营在「任务详情 → 执行记录」看每次运行（run）的批次日志；应用本机日志在 `logs/<job>/`，默认保留 48 小时，服务端日志正文按 72 小时清理。

### 关键标识

| 标识 | 含义 |
|------|------|
| `record_id` | 飞书记录 ID，定位商品源数据 |
| `task_id` | TaskHub 任务 ID，对应一次任务配置 |
| `run_id` | 某次领取执行的批次 ID，对应一次日志与结果 |
| `DEVICE_ID` | Worker / 设备身份，一机一个 Scheduler |
| `shop_key` / 子账号 | 店铺业务标识与登录身份；账号可限定可用设备 |
| 商品 ID | 平台保存/提交后返回，是补回写和防重复发布的依据 |
| `job` / `payload` | 任务注册名与业务参数，CLI 与调度统一使用这一形状 |

---

## 4. 目录地图

| 目录 | 职责 | 规模参考（文件数 / 行数，不含依赖） |
|------|------|------|
| `apps/` | 可调度任务入口与注册表，CLI `python -m apps` | 9 Python 文件，约 3.1k 行 |
| `scheduler/` | Windows Worker 常驻：心跳、领单、并发监护、子进程执行、租约、更新重启、日志回传 | 6 文件，约 0.8k 行 |
| `taskhub_server/` | FastAPI 双队列网关：调度、IAM/RBAC、WebSocket、更新协调、MeshCentral 接入、存储层 | 约 8.2k 行 |
| `common/` | 公共能力：飞书、浏览器/CDP、MySQL、验证码、接码、TaskHub 客户端、日志、CDP 默认值 | 约 8k 行 |
| `doudian/` | 抖店登录/会话/发布流水线/飞书取数/签名/回写 | 约 13k 行 |
| `tmall/` | 天猫千牛登录/类目 schema/表单组装/草稿与正式提交/回写 | 约 5.2k 行 |
| `pdd/` | 拼多多纯接口上架、线上类目属性、规格、素材、装修、多账号会话、商品管理 | 约 23k 行（含包内测试） |
| `bianjie/` | 边界 BI：登录、设备库、词根/需求/关键词查询 | 约 2.5k 行 |
| `kwaixiaodian/` | 快手小店生意通协作视频查询与会话维护 | 约 0.7k 行 |
| `web/taskhub-admin/` | Vue 3 管理后台源码（`src/` 约 5.2k 行；`node_modules` 不入库） | 19 个源文件 |
| `deploy/` | Dockerfile、Compose、Nginx、环境模板、宿主机更新代理 `update_host.py` | — |
| `docs/` | 部署运维、业务手册、公共模块手册、风控说明、历史设计稿 | — |
| `scripts/` | Git 推送拉取、拼多多诊断/审计/计时、Markdown 转 Word 等维护脚本 | — |
| `tests/`、`pdd/tests/` | pytest 测试，共 40 个测试文件；本次收集到 286 项用例 | 约 4k 行（顶层 tests） |

> 另有本地产物目录：`.chrome_automation_profile/`、`.chrome_profiles/`（拼多多多账号暂留例外）、`logs/`、`.tmp/`、`hub.db` 等，均不属于业务源码。

---

## 5. 核心模块

### 5.1 TaskHub Server（`taskhub_server/`）

- **双队列**：
  - 设备调度队列（主路径，多脚本）：`GET /dispatch/next`、`POST /dispatch/renew`、`POST /dispatch/ack`，由 `python -m scheduler` 使用。
  - 旧渠道商品队列（兼容）：`/tasks/*`、`/task-statuses`、`/task-status`，按 `channel + shop` 收发，旧 `take_task` / `mode=loop` 使用。
- **管理 API**：`/api/admin/*`（应用、设备、店铺、子账号、任务、批量操作、渠道商品导入/复制等），支持 JWT 或网关令牌。
- **登录与权限**：`/api/auth/*` 登录签发 HS256 JWT；`/api/admin/iam/*` 管用户、角色、权限码；预置 `admin` / `operator` / `viewer`；无自助注册。
- **实时推送**：`WS /api/ws?token=...`，任务变更经 Redis Pub/Sub 广播；Redis 断开时仍能通过数据库领单，恢复后前端补查。
- **数据与一致性**：生产 MySQL 调度库（专用库/账号，可选 `TASKHUB_MYSQL_*` 覆盖），Redis 只做通知和唤醒；测试用独立 SQLite。写事务加锁，领取由事务与状态条件保证单消费者，ack 对终态幂等；后台维护循环回收过期租约、晋级到期计划、清理日志。
- **租约**：领取默认 600s 租约，Worker 定期续租；单次执行最长占用默认至少 7200s 且 ≥ 6×租约；设备/RPA 心跳超时默认 90s 视为离线。
- **上下游与飞书准备**：任务可带上游（如 `feishu_prepare_product`）；上游成功后按 `result_key` / `target_key` 创建下游发布任务，限流与临时错误退避重试；上游 `source.record_id` 可改后重启。
- **批次更新**：`managed_update` 协调器 + 宿主机代理 `deploy/docker/update_host.py`；更新 Server 暂停全局领单并等在途任务，更新 Worker 按设备停补领、空闲后并行更新，支持单机取消/重试、常驻脚本重启。
- **可选 MeshCentral**：`mesh_desktop.py` 调 MeshCtrl 为指定设备签发约 5 分钟桌面分享，设备页嵌入远程桌面和卡片快照（只读会话采集）。
- **兼容旧网关**：`TASKHUB_LEGACY_BASE_URL` / `TASKHUB_LEGACY_TOKEN` 用于查询和复制独立旧网关 `https://hub.waai.space` 的渠道任务。

### 5.2 Web 管理后台（`web/taskhub-admin/`）

Vue 3 + Vue Router + Element Plus + Axios + Vite + 原生 WebSocket。页面（按权限过滤）：

- 登录；总览（网关/队列概况、导入旧队列）；
- 应用管理（登记应用、默认参数、可用状态、单设备并发上限 `max_concurrency`）；
- 设备管理（心跳/RPA 在线、IP、Mesh 节点、远程连接、快照、批次更新、取消/重试）；
- 店铺管理（店铺、平台、子账号、可用设备）；
- 任务管理（创建、立即/定点/Cron、优先级、允许设备、有效期、payload、上下游、筛选分页、排队原因提示、取消、批量操作、执行记录与日志）；
- 渠道队列（兼容旧商品单）；
- 运行日志；用户管理；角色权限。

开发：`cd web/taskhub-admin && npm run dev`（代理到本地 taskhub_server）；构建：`npm run build`。

### 5.3 设备 Worker（`scheduler/`）

- 入口 `python -m scheduler`；每台设备仅启动一个。按 `DEVICE_ID`（命令行 > `DEVICE_ID` > `SCHEDULER_DEVICE_ID`）领单，支持 `--max-tasks N`、`--once-empty-exit`、`--wait` 等联调参数。
- 用 spawn 子进程执行应用（Windows 兼容、可单独终止取消），任务环境变量在子进程内按 `env_packages` 加载，避免并发任务互相污染；父进程用线程池监护、续租、回传日志。
- 并发：同一平台应用默认单设备 1 个，可在 1–8 间配置（如飞书准备可并行）；抖店/天猫/拼多多上架在同一设备合计只允许 1 个（共用浏览器槽位）；普通任务合计最多 8 个 + 1 个上架槽，单 Worker 最多监护 9 个任务。
- 心跳双报：设备在线 + RPA 在线；租约失效/取消时终止对应子进程，不影响其它任务。
- 支持「更新并重启」：停止补领、等在途完成、更新仓库并重启常驻脚本；失败恢复条件在部署手册。
- 注意：需要真实浏览器操作时，应由已登录 Windows 交互会话用户运行。

### 5.4 任务入口 `apps/`（5 个内置任务）

| JOB_NAME | 模块 | 做什么 |
|----------|------|--------|
| `feishu_prepare_product` | `apps/feishu/prepare_product.py` | 读飞书商品与关联模板，产出标准 `task_param`（标题、类目、品牌、运费、属性、规格、素材引用）；只查数据，不下载素材 |
| `doudian_publish` | `apps/doudian_publish.py` | 抖店发布（浏览器准备登录/选店/采签 + 业务接口提交） |
| `tmall_publish` | `apps/tmall_publish.py` | 天猫千牛登录 + 类目 schema + 传图 + 表单提交（仓库草稿或正式） |
| `pdd_publish` | `apps/pdd_publish.py` | 拼多多纯接口发布（会话 → 素材 → 类目/属性/规格 → 草稿 → 装修 → 提交 → 校验） |

约定：每个任务模块定义 `JOB_NAME` 和 `run(payload) -> dict`，import 时 `register(JOB_NAME, run)`；`registry.run_job` 统一挂运行日志，结果 `ok=false` 视为失败。本地唯一入参是 JSON 文件（`job`、`payload`、可选 `env_packages`）：

```powershell
python -m apps list
python -m apps apps/jobs/tmall_publish.example.json
```

网关直接建任务时只填业务 `payload`，不再包 `job` 外壳。调度信封为 `{job, payload, task_id, device_id}`。

### 5.5 公共能力 `common/`

| 子包 | 作用 |
|------|------|
| `common.feishu` | 飞书应用鉴权、多维表记录读写、附件/素材下载、Webhook 通知 |
| `common.browser` | Chrome 启动与统一 CDP 附着、Cookie 同步/导入、页面 RPA 动作、网络监听、单一自动化 profile |
| `common.db` | MySQL 公共连接与配置、词根 SQL |
| `common.jfbym` | 云码 HTTP 验证码识别客户端 |
| `common.captcha` | 本地双缺口滑块匹配（numpy + OpenCV）与腾讯滑块云码双图/单图方案 |
| `common.sms` | 短信验证码轮询与抽码（MySQL 业务库） |
| `common.fnyunhao` | 蜂鸟云号 HTTP 接码（只取最新一条）、Token 换票（同自动化 Chrome 过滑块） |
| `common.taskhub` | TaskHub 网关客户端、租约保持、影刀兼容队列入口、本机部署辅助 |
| `common.envload` | 分层 `.env` 加载（先根后业务包） |
| `common.runlog` | 运行日志落盘、脱敏、保留策略 |
| `common.defaults` | CDP 地址解析顺序：`CHROME_CDP` → 业务 `*_CHROME_CDP` → `http://127.0.0.1:9222` |

### 5.6 三个上架平台

#### 抖店 `doudian/`
- 结构：`client.py`（接口会话）、`browser/`（登录、短信、切店、运行时、CDP 登录态）、`session/`（Cookie 导入/同步/查看）、`publish/`（上架流水线、类目、表单、测计量属性、尺码、签名、风控、飞书取数与素材/规格落库）。
- 流程：`DoudianPublishBrowser` 准备/核验目标店铺 → 取类目与表单要求 → 素材下载解压与图位校验（电脑图 1:1、手机图 3:4、详情首图接切片）→ 属性/规格/价格库存/运费组装 → 采签或页内现签（`msToken`、`a_bogus` 等动态值，不硬解）→ `getSchema` / `addWithSchema` 提交 → 可回写飞书和 MySQL。
- 关键设计：浏览器实体用于登录与发布页上下文采签，业务请求主要走 API；`ensure_login=false` 可跳过登录等待；`DOUDIAN_CAPTCHA_WAIT` 人机验证时页面阻塞等待人工（默认 600s）；`do_submit=false` 试跑仍可能真实传图与查 schema；飞书准备自动生成的下游会恢复正式提交默认值。
- 文档：`doudian/docs/README.md`、`PUBLISH_FLOW.md`、`SIGN_DYNAMIC.md`、`LOGIN_YINGDAO.md`。

#### 天猫 `tmall/`
- 结构：`browser/`（密码/短信登录、滑块、运行时）、`session/`、`publish/`（类目与类目页、schema、AI 选类、上传、表单组装、草稿/正式提交、飞书映射与回写、规格落库）。
- 流程：登录并核验店铺（会话店名需与任务店名一致，或可用千牛工作台校验）→ 类目/schema（每类目字段不同，动态探测图位与必填）→ 上传电脑/手机/白底/详情/SKU 图（校验比例与数量）→ 组装属性、多规格 `customSaleProp` + `sku[]` → `previewDraftSubmit` 预检 → `submit.htm`。
- 模式：`submit_mode=formal`（默认，立即上架，`shelfTime.type=0`）与 `warehouse_draft`（`type=2` + draft 提交，仅保存草稿）。正式返回成功但解析不到商品 ID 按失败处理（`ok=false`，飞书写数据异常）。正式成功可回写飞书并写 MySQL；草稿成功只更新备注。
- 节奏与风控：可配传图间隔、上传后/上架后随机等待；滑块/x5sec 时阻塞，人工输入 `continue` 后重试（默认最多 3 次）；`skeleton_only` 仅验证登录、会话、类目页；`use_probe_defaults` 只供联调。
- 文档：`tmall/docs/PUBLISH.md`、`LOGIN.md`、`PUBLISH_PROBE.md`。

#### 拼多多 `pdd/`
- 定位：全链路 HTTP 接口发布。结构：`client.py`（节流/请求头/Cookie）、`login.py`、`session/`（多店铺 Session 档案、刷新、监听、浏览器导入）、`category_online.py` 与 `attr.py`（线上实时类目/属性模板，本地映射兜底）、`spec.py`、`galerie.py` / `image_prep.py`（传图与图片处理）、`publish/`（`auto_run` 编排、`pipeline` 流水线、`commit` 保存/提交、`decorate` 详情装修、`images` 素材分流、`taskparam`、`feishu` 回写）、`goods.py` / `goods_admin.py` / `material.py`（查商品、管理、素材）。
- 主链：`scheduler → apps.pdd_publish → auto_run → publish_from_task_params → GoodsDraft`；常规顺序：传图 → `create_new`（或复用/克隆草稿）→ `goodsCommit/action/edit` 保存草稿 → `decoration/commit/save` 保存详情楼层（默认启用、有楼层时）→ 按 `do_submit` 调 `submit` 正式提交 → 可选线上校验（商品页与后台素材）→ 报告与飞书回写。
- 参数：`task_params` 为主；`mode=once` 为单笔；`do_submit` 控制是否正式；`dry_run` 生成请求体预览（应用入口跳过上传/草稿/提交，仍可能联网查类目、登记规格值）；`verify`、`account`、`session_path`、`report_path` 等见应用 docstring。
- 业务要点：价格元/分同时填（SKU `multi_price`/`price` 分，`*_in_yuan` 字符串元；商品 `market_price` 分；商品重量 kg float、SKU 重量克 int）；单 SKU `spec=""`、多 SKU 为对象数组；`gallery[].type` 1 主图 / 2 详情；详情独立装修接口；素材分流忽略手机主图；规格图按名称匹配；平台错误码表（`43001` 会话过期、`54001` 频控、`40002` 短时风控、`610003` 需先 save、`1000132` 素材短标题等）集中在 `publish/commit.py` 的 `ERROR_HINTS`。
- 注意：应用入口只给 `feishu_filter` 公式且未显式给 `mode` 时，默认可能落到兼容旧队列的 `loop`；走单笔务必显式 `mode="once"`。底层 `python -m pdd publish run --dry-run` 会真实保存草稿，与应用入口 `dry_run` 不同。
- 文档：`pdd/docs/README.md`（接口手册）、`AGENT-INTERFACE.md`、`DIRECTORY-FLOW.md`、`CATALOG-ATTR-ONLINE.md`。

### 5.7 数据查询业务

- **边界 BI `bianjie/`**：登录（AES 密码 / RSA `access-referer`）、设备 ID 采集与设备库（`BIANJIE_DEVICE_ID` > 本地设备库 > 自动采集落库）、词根/需求/关键词/商品/拼图查询、单条验证命令；入口 `python -m bianjie`，Session 为 `bianjie/.bianjie_session.json`。当前单条验证不自动全量循环或写飞书。
- **快手小店 `kwaixiaodian/`**：生意通协作视频查询、日期对比、Cookie 会话导入；入口 `python -m kwaixiaodian`。

### 5.8 部署、脚本与测试

- **部署**：`deploy/docker/compose.yaml` + 可选 overlay：`compose.mysql.yaml`、`compose.redis.yaml`、`compose.existing-redis.yaml`、`compose.data.yaml`（项目内 MySQL+Redis）、`compose.meshcentral.yaml`；配置模板 `compose.env.example`；Nginx 模板在 `deploy/nginx/`；容器 Web 同源转发 API。
- **运维手册**：`docs/TaskHub环境安装与部署.md`（当前配置、启动、首次部署、Worker 安装、批次更新、排障、数据备份、MeshCentral）；另有 `docs/虚拟内网与Windows-SSH接入.md`。
- **脚本**：`scripts/git_push.py` / `git_pull.py`（触发词驱动的固定流程，冲突以本地为准，自动排除敏感与环境文件）、`pdd_timing.py` / `pdd_progress.py` / `pdd_goods_audit.py`（诊断）、`_md_to_docx.py`、影刀相关辅助脚本等。
- **测试**：`python -m pytest -q`；覆盖调度租约/确认、MySQL 适配与迁移、Redis 事件、并行 Worker、管理端更新与重启、飞书准备下游、各平台发布回归（图片、规格、价格、会话、滑块等）。

---

## 6. 配置与凭据

| 位置 | 放什么 |
|------|--------|
| 仓库根 `.env` | 公共配置：`FEISHU_*`、`MYSQL_*`、`JFBYM_*`、`FNYUNHAO_*`、`TASKHUB_*`、`DEVICE_ID`、`CHROME_CDP` 等 |
| 业务包 `.env`（`doudian/`、`tmall/`、`pdd/`、`bianjie/` 等） | 平台账号入口、表定位、业务开关；示例见各自 `.env.example` |
| 部署环境（Compose 环境文件，在部署仓库外） | 注入容器的网关令牌、JWT 密钥、初始管理员、数据服务连接 |
| 管理后台「店铺管理」 | 店铺、平台、子账号、允许设备，随任务/领取下发 |
| 本机 Session 与浏览器 | 各平台登录 Cookie（gitignore）、统一 `.chrome_automation_profile/`（拼多多多账号 `.chrome_profiles/` 暂留） |

规则与红线：

- 只提交 `*.env.example`；真实 `.env`、Cookie/Session、令牌、浏览器 profile、`hub.db*`、日志、`.tmp/` 不入库。
- 新增库须在导入处注释用途并同步 README/AGENTS 的依赖表；业务代码要求写讲解型中文注释（为什么这样做、涉及协议/知识点、库用途）。
- 公共层（`common/` 与多处复用的业务公共 API）先搜复用；新增/修改公共方法前须征得用户同意。
- 日志与 CLI 输出中的 token 必须脱敏。登录字段与加密参数须与前端/抓包对齐，不擅自"优化"算法。
- Git 推送/拉取按约定走脚本，不手敲 `git add/commit/push/merge`。

---

## 7. 本地运行与验证（命令速查）

```powershell
# 依赖
pip install -r requirements.txt

# 任务与调度
python -m apps list
python -m apps apps/jobs/doudian_publish.example.json
python -m scheduler                       # Windows Worker 常驻
python -m scheduler --max-tasks 1 --once-empty-exit   # 仅隔离测试网关

# 后端（开发）
python -m taskhub_server --reload         # 默认 127.0.0.1:8088

# 前端
cd web/taskhub-admin; npm run dev         # npm run build 出产物

# 测试
python -m pytest -q
```

- 试跑开关（必须用布尔值）：抖店 `do_submit=false`、`update_feishu=false`；天猫 `skeleton_only=true` 或 `submit_mode=warehouse_draft` + `update_feishu=false`；拼多多 `mode="once"`、`dry_run=true`、`do_submit=false`、`update_feishu=false`。试跑仍可能登录、下载/上传素材、写平台草稿或联网查类目，务必用独立测试店铺与测试素材。
- 生产 Worker 在根 `.env` 配置 `TASKHUB_BASE_URL=https://taskhub.waai.space`、唯一 `DEVICE_ID` 与匹配 `TASKHUB_TOKEN`。

---

## 8. 排障入口

| 现象 | 先看哪里 |
|------|----------|
| 任务一直「排队中」 | 是否已进设备调度队列（不是旧渠道队列）、是否到时间、设备是否启用、子账号允许设备是否匹配、执行批次是否有效、是否处于更新维护 |
| 失败 / 需要重试 | 任务详情 → 执行记录 → 最新 run 批次；找第一条有业务含义的错误；再看 `logs/<job>/` 本机日志 |
| 飞书准备失败 | 飞书应用权限、`record_id`、表定位、商品是否关联属性/规格；限流与临时故障可重试 |
| 素材失败 | 下游 run 记录中的压缩包下载、解压、图位与比例信息 |
| 平台已返回商品 ID 但回写失败 | 先核验平台商品，再补回写；不要直接重提交，避免重复发布 |
| 新设备登录失败 | 管理后台店铺/子账号/允许设备与实际领取设备；本机 Session 是否存在并属于目标店铺 |
| 提交出现在途中断且结果不明 | 先核对平台和飞书商品 ID，再决定是否重新入队 |

---

## 9. 当前状态与注意点（2026-12-16）

- `git status` 显示未跟踪：`hub.db`、`pdd/.env`、`kwaixiaodian/.env`。前两者为本地运行库/业务凭据，推送时须确认不进仓库；建议在提交前清理或确认忽略规则覆盖（文档本身未读取这些文件内容）。
- 仓库文档中有一部分按日期保存的设计稿与历史记录（如 `docs/superpowers/specs/`、拼多多早期复盘口径）；生产参数以当前部署手册、源码与运行配置为准。历史文档里的旧状态（如"编排层未开工"）已落后于现状，当前 `pdd_publish` 已接入调度。
- `docs/模块功能与使用手册.md` 覆盖模块较多，适合作为人工阅读入口；但代码/字段级口径以各平台 README 和源码为准。
- 本次核对：pytest 能收集 286 项测试；未执行全量测试，也未改动业务代码，仅新增本梳理文档。

---

## 10. 推荐阅读顺序

1. `README.md` → `docs/模块功能与使用手册.md`（全局与一次任务）
2. `docs/TaskHub环境安装与部署.md`（部署、更新、排障）
3. `docs/公共模块使用手册.md`、`docs/爬虫与RPA脚本开发配置指南.md`、`docs/飞书工作流创建TaskHub任务.md`、`docs/任务节点与上下游协议.md`
4. 按平台：`doudian/docs/README.md`、`tmall/docs/PUBLISH.md`、`pdd/docs/README.md` + `AGENT-INTERFACE.md`
5. `AGENTS.md`（编码规范、公共方法审批、Git 工作流）
