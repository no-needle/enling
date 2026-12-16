# pdd — 拼多多商家后台客户端

本包面向拼多多商家后台。商品发布使用 HTTP 接口；按店铺刷新会话时，必要的登录与二次验证在商家后台官方页面完成。

新建商品与克隆商品已有真实提交成功记录。历史成功报告缺少最终在线回查，上架验收还需核对同一商品的 `verify.state`。

## 生产运行

生产上架和会话刷新由独立 Windows Worker 执行。Worker 根 `.env` 配置 `TASKHUB_*`、`DEVICE_ID` 和按需使用的 `MYSQL_*`，`pdd/.env` 配置店铺目录和会话相关参数。各账号 Chrome、CDP 端口、会话文件和素材保留在 Worker 本机。

Worker 经 TaskHub 生产 HTTPS 入口领单，配置 MySQL 接码时从业务短信表读取验证码。任务事件由 TaskHub Server 转发。 [生产入口](https://taskhub.waai.space/) · [TaskHub Docker 部署手册](../../docs/TaskHub环境安装与部署.md#server) · [拼多多目录与流程](DIRECTORY-FLOW.md)

## 按飞书店铺名称刷新会话

两个入口共用同一段实现（`pdd/session/refresh.py`）：**手动** CLI 立刻刷一次，
**调度** 任务按飞书店铺队列刷。校验步骤完全一致，不存在「手动刷是好的、队列刷是坏的」。

### 手动刷新（人在电脑前）

```powershell
# 1) 先看哪些店能刷：左边是飞书「销售店铺」全名，右边是本地会话别名
python -m pdd session refresh --list-shops

# 2) 刷一个店：本地 Cookie 还有效就只重新采集；掉了会开浏览器登录（必要时等你过验证）
python -m pdd session refresh --shop 哇爱旗舰店

# 3) 一次刷完索引里所有已绑定店铺
python -m pdd session refresh --all

# 4) 本地文件看着没过期、但服务端已经掉线：强制走浏览器重新采集/登录
python -m pdd session refresh --shop 哇爱旗舰店 --force
```

退出码：`0` = 全部成功；`1` = 有店铺失败（看输出的 `status`）；`2` = 参数互斥
（`--shop` 与 `--all` 只能给一个）。加 `--json` 输出结构化结果，给脚本解析。

`--shop` 要填**飞书里的店铺全名**（`--list-shops` 列出来的那个），不是会话文件名
`哇爱-旗舰店`。刷成功一次会把店铺全名回写进账号索引，之后 `session list` 就能看到绑定。

### 调度刷新

在仓库根目录执行：

```powershell
python -m pip install -r requirements.txt
python -m apps apps/jobs/pdd_session_refresh.example.json
```

样例的唯一业务参数是 `payload.shop`，请填写飞书「销售店铺」中的全名。根 `.env` 配置 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET`；`pdd/.env` 配置 `PDD_SHOP_CONFIG_BASE`（店铺配置表链接中 `/base/` 后的标识）。飞书应用需要能读取「销售店铺」和「平台账户」及对应字段。只在官方页面需要重新登录时读取匹配账户的账号密码。

本地账号须有已登记的浏览器地址。可用 `python -m pdd session list` 查看绑定、
`python -m pdd session refresh --list-shops` 对照飞书店铺全名；首次使用按后台身份核对后写入店铺全名。独立刷新和带 `shop` 的上架任务共用同一检查。登录页要求短信或图形验证时，操作人在浏览器完成；超时后保留页面，完成后可重跑同一任务。

账号登录读取飞书「平台账户」的「账号」「密码」。同一账号发起的官方验证页若出现空的「绑定手机号」输入框，任务会从同一条启用记录的「手机号码」预填。已有手填内容会保留；操作人在该页面发送短信并填写验证码。旧验证页缺少本次登录的账号标记时，手机号也由操作人填写。

刷新任务使用标准库 `msvcrt`（Windows）或 `fcntl`（POSIX）互斥访问同一账号。进程退出时操作系统会释放锁。

### 身份判定：`/latitude/queryUserInfo` 已下线（2026-12-04 实测）

旧的 `POST /latitude/queryUserInfo` 现在**无论带不带 Cookie 都回 `40010 未知URL`**。
它过去同时承担「判断登录态」和「取店铺名」两件事，一断就把整条刷新链路变成
`probe_unavailable`——永远不重登，`--force` 也救不回来。现在拆成两步：

| 要判断什么 | 用什么 | 判据 |
|------------|--------|------|
| 登录态还在不在 | `POST /janus/api/user/queryUserPermissionByUserId`（只读） | `success=true` 且 `errorCode=1000000` 算活；`43001/43002/40001` 或 401 算掉线 |
| 浏览器里是不是本店 | `localStorage.pddUser` 的 `username` | 以飞书店铺名**开头**即算同一家（实测值是 `哇爱旗舰店 数据板`，带工作台后缀，不能全等） |

`localStorage` 读不到（刚登录 / 清过缓存）时只校验登录态、店名放行：一个 CDP 端口
只允许绑定一个账号（`_binding` 会拦 `browser_binding_ambiguous`），串店风险已被结构性限制。

### 短信二次验证：先自动补码，拿不到才交回人工

官方登录页提交账号后常弹「绑定手机号 + 短信验证码」。`pdd/session/_shop_browser.py`
按下面的顺序处理，两条路都要求「服务端确认登录有效 + 浏览器里确实是本店」才落盘：

1. **预填手机号**：从飞书同一条启用「平台账户」记录的「手机号码」填进空的绑定手机号框
   （表 `平台账户`，按 `店铺` 关联 + `渠道=拼多多` + `账号状态=启用` 定位；
   2026-12-04 实测 11 个拼多多店铺全部能取到账号/密码/手机号，账密与店铺一一对应）；
2. **自动补码**：接码源已配置时（根 `.env` 的 `MYSQL_*` 短信表，或只配 `FNYUNHAO_TOKEN`），
   先查接码表里最近 `PDD_SMS_CODE_TTL_SEC`（默认 540 秒）内是否**已经有码**——
   有就直接填（省一次发码额度，也兼容「上一轮发过码但等待先超时」）；
   没有才点「获取验证码」并按 `PDD_SMS_POLL_ATTEMPTS` × `PDD_SMS_POLL_INTERVAL_SEC`
   （默认 30 × 6 秒）轮询接码表拿 6 位码 → 填码 → 点「确认」；
   **只认含 `PDD_SMS_KEYWORDS`（默认「拼多多」）的那几条短信** —— 同一个接码号上还会收到
   抖店/阿里云/三千跨境等验证码，2026-12-04 实测表里最新一条就会是别的平台，抓错码白费一次登录；
   没配接码源时**连「获取验证码」都不会点**（不给绑定号白发短信）；
   提交后 30 秒还没跳走视为码错/失效，最多重发 `PDD_SMS_ATTEMPTS`（默认 2）次；
   页面上的验证码框如果已经有人填了（人工手填/上一轮填入），直接点「确认」，不重发；
   `PDD_LOGIN_AUTO_SMS=0` 可关掉这一步（按钮与页面完全留给操作人）；
3. **人工兜底**：接码源没配或取码失败时只打一行 `状态:needs_verification`，
   操作人在已经打开的官方页面自己发码输码，任务继续等 `PDD_LOGIN_TIMEOUT_SEC` 秒。

自动补码**每轮只尝试一次**：接码源取不到码时不会反复点「获取验证码」，避免给绑定号狂发短信。

| 返回状态 | 含义 |
| --- | --- |
| `refreshed` / `relogged` | 已核对后台店铺身份，并以新的 Cookie 通过独立 HTTP 探测后保存。 |
| `valid_local_only` | 本地会话刚通过验证，浏览器不可用或尚未登录。仅当服务端在探测中换发 Cookie 时才更新本地快照的刷新时间。 |
| `needs_verification` | 官方登录尚待完成，旧会话保留。 |
| `slider_required` | 拼多多发码前弹了「请向右滑块完成拼图」。滑块没拖开时短信**根本没发出**，先拖一下滑块（或等风控冷却）再重跑。 |

### 发码前的滑块（2026-12-04 实测）

同一天频繁点「获取验证码」后，拼多多在发码前插入「请向右滑块完成拼图」：

- DOM 特征：`.captcha-wrapper.captcha-wrapper__slider` → `.slide-button`（51×51 手柄）+ `.slide-handlebar`（272×32 轨道）；
- 背景是 272×130 的拼图：一块灰度拼图块 + 一个缺口，CSS 宽 272、图片宽 320（DPR 1.176），位移 = (缺口 x − 拼图块 x) × 272/320；
- 页面同时会多出 `msfe-pc-cookie-captcha-token` cookie，可当作「已进入风控态」的信号；
- 实测后果：滑块不放行时**接码表里永远等不到拼多多的码**（同一时段别的平台短信仍能入库，说明入库链路正常），
  所以 `slider_required` 必须和「没收到短信」区分开，别误判成接码源坏了。
| `shop_not_found` / `account_disabled` / `account_ambiguous` | 检查飞书的渠道、店铺关联与启用状态。 |
| `binding_missing` / `browser_binding_missing` / `shop_mismatch` | 检查本地别名、浏览器端口和商家后台实际店铺。 |
| `refresh_in_progress` | 该账号正在刷新，结束后可重新检查。 |

Cookie 的 `expires` 表示浏览器记录的期限。持久化时间、最近探测成功时间以及守护器默认的 20 秒同步间隔都不能推算服务端何时让登录失效。以任务返回的 `checked_at` 和 `refreshed_at` 分别查看验证与刷新时间。会话存放在 Git 已忽略的本地账号目录。

**多账号已支持**：一个仓库目录管多个店铺（`pdd/.pdd_sessions/<渠道>_<店铺名>.json`），
每个账号的 Cookie 在每次请求后自动比对指纹并**实时落盘**，另有 `session watch`
守护进程持续从各账号的 Chrome（不同调试端口）把刷新后的 Cookie 同步回来。
见「多账号：两个店铺同时跑」一节。
 
## 目录结构

```text
pdd/
  __init__.py               # 包导出：PddClient / PddGalerie / AntiContent / 错误类型
  __main__.py               # python -m pdd 入口
  cli.py                    # session + api + gallery + material + publish + login + goods + anti
  client.py                 # Cookie Session + 通用 GET/POST + anti-content 注入 + 节流 + 限流/网络退避
  login.py                  # 登录：会话探针 + CDP 浏览器登录（账号密码/短信/人工）+ Cookie 落盘
  anti_content.py           # anti-content 三元组 + DevTools 解析 + **CDP 采集 + 8 分钟缓存**
  galerie.py                # 图片素材三段式直传（签名 → 入口 → 收图 → URL）
  material.py               # 素材中心：只读查询 + **写短标题/图片（type 枚举见下）**
  goods.py                  # 上架后校验：商品页状态 + 素材状态（含壳页判定）
  goods_admin.py            # 商品管理：列表 / 草稿单 / 上下架 / 改价 / 前置校验
  publish/
    commit.py               # create_new / save(edit) / submit 三步封装
    _template.py            # 157 字段骨架 + 浅替换
    pipeline.py             # 编排：取数 → 传图 → 建壳 → 保存 → **补短标题** → 提交 → 校验 → 报告
    feishu.py               # 飞书多维表取数 / 结果回写
  queue.py                  # 队列消费（单号）+ **run_multi_account_loop（一进程双号并发）**

  session/
    __init__.py
    import_cookies.py       # Cookie 头 / CDP → Session payload（单账号，底层能力）
    store.py                # **多账号仓库**：别名 → 文件 + 索引 + 原子写 + 跨进程锁 + Cookie 合并
    watcher.py              # Cookie 守护：定时从各账号的 CDP 同步浏览器 Cookie（可多账号并发）
  docs/README.md            # 本文
  .env.example              # 键名模板（真实值写 pdd/.env，已 gitignore）
```

## 全闭环：一条命令发一个商品

```bash
# 1) 登录（先探针，过期才开浏览器；SMS/账号密码/人工三选一）
python -m pdd login

# 2) 上架（登录 → 传图 → create_new → save → submit → 校验 → 报告）
python -m pdd publish run --task-params-file task.json

# 3) 包内 CLI 的 --dry-run 会上传素材和保存草稿，留待人工复核
python -m pdd publish run --task-params-file task.json --dry-run

# 4) 上架后单独校验
python -m pdd goods verify --goods-id 1034788762015
```

也可以走调度入口（与 `apps/` 约定一致）：

```bash
python -m apps.pdd_publish --task-params-file task.json
python -m apps.pdd_publish --record-id recXXXX --table-id tblXXXX --app-token basXXXX
```

### 预览请求和保存草稿

- `python -m apps.pdd_publish --record-id recXXXX --shop "店铺名称" --dry-run` 生成请求体预览。生产 `once` JSON 使用 `payload.dry_run=true`。预览用占位 URL 表示本地图片，跳过上传、保存草稿和正式提交。准备过程仍可能查询平台并登记规格值。
- `python -m apps.pdd_publish --record-id recXXXX --shop "店铺名称" --no-submit` 会实际传图并保存草稿。生产 `once` JSON 设置 `payload.do_submit=false` 即可走草稿分支。
- 包内 `python -m pdd publish run --task-params-file task.json --dry-run` 也会实际传图并保存草稿。用此入口验证后台草稿时，以返回的商品和提交单 ID 定位。

### 五步链路（与影刀流程一一对应）

| 步 | 影刀动作 | 接口版实现 | 模块 |
|----|----------|-----------|------|
| 1 | 打开商家后台并登录 | 会话探针 → CDP 登录 → `.pdd_session.json` | `pdd.login` |
| 2 | 选类目 / 填规格价格库存 | `GoodsDraft` + 157 字段模板 | `pdd.publish.commit` |
| 3 | 上传主图/详情图 | galerie 三段式直传 | `pdd.galerie` |
| 4 | 点提交 | `create_new` → `edit` → `v2 submit` | `pdd.publish.commit` |
| 5 | 打开手机端商品页核对 | 商品页 + 素材状态校验 | `pdd.goods` |

编排层负责把这些串起来并容错（重试 / 建壳幂等 / 报告落盘 / 飞书回写）：`pdd/publish/pipeline.py`。

### 设备调度 `once` 与旧商品队列 `loop`

生产由 `python -m scheduler` 按 `DEVICE_ID` 请求 `/dispatch/next`，接收 `job=pdd_publish` 和该商品的 `payload`。任务指定 `mode=once`，提供店铺和 `task_params`，或提供 `record_id` 在执行时读取飞书。设备回报本次执行结果。旧商品队列 `loop` 继续按渠道和店铺领取引用：

```
取任务(take_task) → record_id → 飞书取数(复用抖店 loader) → 纯接口上架 → 飞书回写 → ack
```

单次发布由 `pdd/publish/auto_run.py` 编排。先校验目标店铺会话，再按 `task_params` / `record_id` 取数。飞书素材保存在 `pdd/.tmp/assets`，也可用 `--asset-dir` 指定目录。发布报告记录拼多多返回的图片 URL、商品 ID 和提交结果。旧商品队列确认结果在命令输出的 `acknowledged` 字段中。

```powershell
python -m apps.pdd_publish --record-id recXXXX --shop "店铺名称" --no-submit
```

上架数据需能解析到拼多多叶子类目、运费模板和商品素材。类目可传完整名称，由线上类目树解析，也可在「类目ID」提供逗号分隔的数字层级。素材目录分流后，详情第一张复用电脑主图首张，随后接详情切片。显式图片字段在没有素材目录时可直接使用。

### 单次发布（`pdd/publish/auto_run.py`）到底做了什么

> 下表是 2026-12-04 记录的**原 `auto.py` 八步链路**（该模块已于 2026-12-07 删除）。
> 现行入口 `auto_run.py` 在此基础上多了 anti-content 临时注入、类目四级在线下钻、
> 规格值登记、素材按目录四类分流，实际步骤以 `auto_run.py` 的模块 docstring 为准。

旧链路的步骤及失败结果记录如下：

| 步 | 动作 | 失败时 |
|----|------|--------|
| 1 | **判登录态**：`auto_login=true` 时先跑 `pdd_session_refresh`（探针 → 必要时浏览器登录 → 身份复核 → 落盘）；`--skip-login` 时只发只读探针 | `session_expired` / `session_probe_failed`，**不取任务** |
| 2 | **取任务**：`TaskHubClient.take_task(channel, shop, consumer)`，只拿到 `record_id` | 空队列返回 `count=0`（不是错误） |
| 3 | **取飞书数据**：`load_record(record_id)`（复用抖店 loader，带重试） | 抛 `PddFeishuError` |
| 4 | **拼 JSON**：`shape_task_params_from_record` → `to_pdd_task_params` → 补 `cat_ids` / `品牌属性pid` / `商品描述` / `goods_properties` | 缺类目 ID 直接报「飞书商品缺少拼多多类目 ID」 |
| 5 | **图片落本地**：`prepare_images`（Range 断点续传解压素材 zip），按「电脑端主图-其他素材 / 详情页切片-其他素材」分主图与详情图 | 没有主图时报「素材中没有可上传的主图」 |
| 6 | **上传拿 URL**：`resolve_image_urls` → galerie 三段式直传（签名 → 入口 → 收图） | 网络类重试 `PublishOptions.retries`（默认 2）次，业务错误直接抛 |
| 7 | **拼发布报文**：`build_draft_from_task_params` → `build_body`（157 字段；主图 `type=1`、详情图 `type=2`） | — |
| 8 | **发发布请求**：`create_new` → `save(edit)` → `submit` → 线上校验 → 回写飞书 → ack | `1000132` 直接抛错（拼多多不用短标题，见下文「1000132 的真相」） |

飞书「上架商品表」要能跑通拼多多，至少要有这些列（缺一列就卡在对应步骤）：

| 列名 | 用途 | 备注 |
|------|------|------|
| `类目ID` | `cat_ids` + `cat_id` | 拼多多四级类目数字，逗号分隔；只给类目名无法换算出 ID |
| `运费模板id` / `cost_template_id` | `cost_template_id` | 抖音口径的「运费模版」文本换不出这个 ID |
| `售价元` | `售价`（×100 换成分） | **唯一认的价格键**，强制 ×100；裸键 `售价/价格` 不再参与。表里没有这列时，自动取规格模版表的「价格」（元） |
| `库存` | SKU 库存 | — |
| `重量克` | 商品重量（kg）与 SKU 重量（g） | 缺省 0 会被平台判轻 |
| `链接长标题` / `产品短标题` | 商品标题 / 短标题 | 短标题列**忽略**（拼多多不用短标题） |
| `品牌` | `品牌` / `品牌属性pid` | 品牌属性名要能对上平台品牌库 |
| `资料文件夹地址` / `素材附件` / `选择素材` | 素材 zip | 解压出主图与详情图两个目录 |

> 2026-12-04 实测：现有共享上架商品表是**抖音口径**（`销售渠道=抖音`，只有「1级/2级/3级类目」「运费模版【小宋】」这类文本），
> 没有 `类目ID`、`运费模板id`、`售价元`、`库存`、`重量克`。拼多多要跑通，需要运营在表里补齐这几列。

### 保存草稿（`edit`）的实测必填项（2026-12-04 真机）

拿 `pdd/.tmp/probe_save_draft.py` / `probe_save_required.py` 各建壳一次、真机保存，结论：

| 字段 | 保存草稿是否硬必填 | 实测行为 |
|------|----------------|----------|
| `cat_id`（末级类目数字 ID） | **是** | 缺了先报「分类不能为空」，我们的编排更早在拼 JSON 时就拦下（「飞书商品缺少拼多多类目 ID」）|
| `image_url` + `gallery`（至少 1 张 `type=1`） | **是** | 缺图报「商品轮播图数量必须在1-20张之间」|
| `skus[].price / quantity` | **是** | 价格/库存为 0 会被判无效 |
| `cost_template_id`（运费模板） | 否 | **故意不给也 `success: true`**；到 `submit` 才要 |
| `propertys_tid`（属性模板） | 否 | 同上，缺了保存照过 |
| `goods_properties` | 否 | 走「品牌 + 品牌属性pid」即可，缺了保存照过 |

所以「保存草稿还缺必填项」这个方向可以排除了：**接口侧只硬要 类目ID + 主图 + 价格/库存**，
而这三样里前两样正是飞书表没给的业务数据。真机上连跑三次（有/无运费模板、有/无属性模板）全部 `{"success": true, "result": true}`。

> 探针会在店里留下测试草稿。删除接口是 `POST /glide/v2/mms/edit/commit/delete`（`{"goods_ids": [...]}`），
> 但同一账号刚被 `40002 操作太过频繁` 冷却住时要等一阵才能清。

### 商详装修（`decoration/commit/save`）与规格阶梯价

**商详装修**（`pdd/decorate.py`）：详情页图片按楼层写，接口是
`POST /glide/forward/gorse/mms/goods/decoration/commit/save`：

```json
{"goods_id": 1038159487501, "goods_commit_id": 207921988723,
 "decoration_floor_list": [
   {"type": "image", "content_list": [
      {"img_url": "https://pfs.pinduoduo.com/...jpeg", "file_id": null,
       "width": 984, "height": 1500}]}]}
```

| 要点 | 说明 |
|------|------|
| 楼层顺序 | `decoration_floor_list` 是**有序数组**，详情页从上往下按它渲染 |
| `width`/`height` | 必须是**真实像素**（前台按它算占位高度），写错会变形；`decorate.image_size` 用 Pillow 读文件头 |
| 图片地址 | 必须是 pdd 图床（`pfs.pinduoduo.com` / `img.pddpic.com`）；本地图先 `PddGalerie.upload_image` |
| `file_id` | 传 `null`（前台新建楼层就是这个值） |
| referer | 同源即可；抓包里带 `id=<commit_id>&goods_id=<goods_id>`，非必需 |
| 与 `gallery type=2` 的区别 | `gallery` 决定 **submit 的「详情图 1~100 张」校验**；商详装修只影响详情页展示，两者互不代偿 |

现行新建流水线先用 `edit` 保存草稿及 `gallery`，有楼层和客户端时默认在提交前调用独立装修保存。`PDD_DETAIL_VIA_DECORATION=0` 只关闭独立调用，`gallery` 中仍含 `type=2`。装修保存和预览结果见报告的 `decoration_save` 步骤，装修保存失败时仍继续处理该商品。

```python
from pdd.decorate import save_image_floors, query_decoration, summarize_floors
save_image_floors(client, goods_id=..., goods_commit_id=...,
                  images=[{"url": "https://pfs.pinduoduo.com/1.jpeg", "width": 1200, "height": 1500},
                          "/abs/path/detail2.jpg"])   # 本地图会自动上传 + 量宽高
summarize_floors(query_decoration(client, goods_id=..., goods_commit_id=...))
```

实测（2026-12-04）：3 张图 save → `{"success": true, "result": true}`；回读 `floors=3 / image_floors=3`。

**规格阶梯价**（`pipeline._sku_multiplier_map`）：多 SKU 时按规格值给倍数，
价格 = 原价 × 倍数（原价优先取**该规格行**的 `价格`，整列没填才用任务里的 `售价`，单位分）：

```python
task["规格参数1-名称"] = "数量"
task["规格参数1-选择"] = "1件,2件,4件,8件"
task["规格倍数"] = [1, 2, 4, 8]     # 或 {"1件":1,"2件":2,"4件":4,"8件":8}
# 结果：拼单价 990/1980/3960/7920，单买价 = 拼单价+1 元后再乘倍数；
# 库存按 SKU 数均分（余数给第一条）；重量默认不跟着倍数走，
# 需要跟着放大就加 "规格倍数计重量": "true"
```

走这条路径会先拉类目规格名（`spec/list_spec_names`）并把候选值展开成笛卡尔积；
拉不到规格名/候选值时自动退回单 SKU（不会生成空 `spec` 的 SKU）。



飞书「渠道类目」表（base `KSnEb…` / 表 `tbl5YuGCyGjrC7DS`）里只有文本
（`一级类目` / `二级类目` / `三级类目` / `渠道类目` / `渠道类目编号` / `属性模版表`），
**没有数字 ID**；而发布要的是末级 `cat_id`。所以把映射固化成本地 JSON：

| 文件 | 内容 |
|------|------|
| `pdd/data/category_map.json` | 49 条类目：`编号 / record_id / 一级 / 二级 / 三级 / cat_id / cat_ids` |
| `pdd/data/pdd_cat_name_ids.json` | 反推原料：在售商品列表里的 `cat_name → cat_id` |

`cat_id` 的来源是**本店在售商品列表**（`/vodka/v2/mms/query/display/mall/goodsList` 每条都带
`cat_id` + `cat_name`）。子账号没有「店铺信息编辑」权限，发布页会 `40010`；类目树接口
`/vodka/v2/mms/cat1List` 调几次就 `54001`，且二/三级接口未公开（`cat2List` 直接 404），
所以走商品列表这条路更稳。

解析规则（`pdd.category.resolve`，都用 `normalize` 归一：全角斜杠→半角、去空白、去 `_拼多多`、
`A>B>C` 取末级）：

1. `三级` / `渠道类目` 精确命中；
2. `一级` / `二级` **唯一**命中（非唯一就跳过，避免「待产用品」这类二级名把一批商品带到同一条）；
3. 名称互相包含且唯一（飞书写「奶粉盒」，映射里是「奶粉储存盒/奶粉盒」——实测就是这条兜住的）。

`auto_run._resolve_category` 的取 ID 顺序：task 里已有 `cat_ids`（≥3 项）+ `cat_id` →
在线四级下钻（`category_online.resolve_online`）→ 本地映射兜底（按
`完整类目` → `渠道类目` → `渠道类目-可选` 试）。都没配到就打告警；缺 `cat_id` 时保存会失败。

```powershell
# 店里新增类目后刷新（只读，翻商品列表反推，会同时回填 category_map.json）
python -c "from pdd.category import refresh_name_ids_from_goods as r; print(len(r()))"

# 手工补某条（例：牙胶）
python -c "from pdd.category import set_cat_id; print(set_cat_id('牙胶', 12345))"
```

**实测**：`cat_ids` 只给末级一个元素（如 `[14883]`）保存草稿同样 `result: true`
（goods 1038161928503），所以映射里只存末级 ID 够用，不必凑四级数组。
>
> 例外：**价格与库存不用补**。商品表 76 个字段里没有价格列，真身在规格模版表
> （`tblWv7…`）的「价格」「现货库存」；`load_task_params` 会按商品表「规格模版」
> 关联名去规格表捞第一条有价的叶子，把「价格」灌进 `售价元`（元 → 分），
> 「现货库存」灌进 `库存`。实测 `load_task_params("reczz28gZD1CKrx1")` →
> 售价 = 890 分（8.9 元）、库存 = 1000。


```bash
# 持续消费（默认）：空队列就继续等，不退出
python -m apps.pdd_publish --loop --shop 哇爱旗舰店

# 跑一批就走（适合定时任务 / 手动补数）
python -m apps.pdd_publish --loop --shop 哇爱旗舰店 --max-tasks 5 --exit-when-empty

# 连跑不停 + 限速：长轮询 20s，单批 10 单
python -m apps.pdd_publish --loop --shop 哇爱旗舰店 --wait 20 --max-tasks 10 --exit-when-empty

# 只看看队列里有什么（不取走）
python -c "from pdd.queue import list_tasks; print(list_tasks(shop='哇爱旗舰店', status='待上架')[:5])"
```

配置：

| 键 | 位置 | 说明 |
|---|---|---|
| `TASKHUB_BASE_URL` / `TASKHUB_TOKEN` | 根 `.env` | 网关地址（只填域名/端口，别带路径）与口令 |
| `PDD_PUBLISH_CHANNEL` | `pdd/.env` | 平台名，默认 `拼多多` |
| `PDD_PUBLISH_SHOP` | `pdd/.env` | 店铺名（队列按 `channel+shop` 隔离），必填 |
| `PDD_PUBLISH_CONSUMER` | `pdd/.env` | 抢单标识，默认 `pdd-auto` |

与抖店一致的三条语义（照搬，不另搞一套）：

1. **空队列不是错误**：`take_task` 返回 `None`，`exit_when_empty=false` 时继续轮询；
2. **必须 ack**：成功 `ok=True`、失败 `ok=False+原因`；缺 `record_id` 的脏任务也 ack 掉，
   否则任务会永远卡在「执行中」；
3. **单笔失败不退出**：循环体整体包 try，失败记账 + ack，继续下一单。

### 队列任务的数据格式（2026-12-02 线上实测）

`GET /task-statuses?channel=拼多多&shop=哇爱旗舰店` 真实返回的一条：

```json
{
  "task_id": "1796030830040-0",
  "channel": "拼多多",
  "shop": "哇爱旗舰店",
  "queue": "…", "qkey": "…", "queue_key": "…",
  "link_no": "LBLJ2026113019346",
  "record_id": "reczz28fq3DQdRy1",
  "consumer": "哇爱011",
  "status": "处理完成",
  "deadline": null,
  "enqueued_at": "…",
  "taken_count": 1,
  "last_error": null,
  "note": "",
  "updated_at": "…"
}
```

- `status` 实测取值：`排队中` / `执行中` / `处理完成` / `失败`；
- 比仓里 `taskhub_server` 的 MVP 多 `queue/qkey/queue_key/deadline/enqueued_at/taken_count/last_error`；
- **队列只带 `record_id` 这把钥匙**，商品正文全在飞书表里（所以取到任务后必须查飞书）。

### 类目 ID：当前唯一硬阻塞（2026-12-02）

飞书只给**类目名**（`孕产妇用品>待产用品>其他`），pdd 的 `edit` 报文要 `cat_id` + `cat_ids`
（四级 id 数组），缺失时报 `分类不能为空`——注意这是 `save` 阶段才报，它之前的
（取数 / 素材 / 传图 / create_new）全部成功。

已确认可用的接口：

```
POST /vodka/v2/mms/cat1List   → [{id:15356,name:"孕产妇用品/孕妇装/营养"}, …]  共 8 个一级
```

二级/三级接口名**未找到**：`/vodka/v2/mms/cat2List`、`/vodka/v2/mms/catList`、
`/glide/v2/mms/category/list` 等全部 `404` 或 `40010 未知URL`。
且直接调 `cat1List` 会触发 `54001 操作太过频繁`（账号级冷却，等了 4 小时仍未解除）。

**下一步三选一**：

1. 飞书表加一列「类目ID」（运营填一次 `15356,xxxx,yyyy`）——最稳，推荐；
2. 用浏览器 UI 走一遍发布流程，把类目树抓下来缓存成 JSON；
3. 让主账号给这个子账号补「店铺信息编辑」权限（页面提示缺此权限）。

### 登录态：PASS_ID 之外还要带 JSESSIONID

2026-12-02 实测：session 里只有 `PASS_ID`（14 个 Cookie）时接口回
`43001 会话已过期`，而同一时刻浏览器里明明是登录状态；把 `JSESSIONID` 一起带上后立刻恢复。

结论：**Cookie 要整罐同步**（`import_browser_session` 全量拉），不要只挑 `PASS_ID`。
另外 CDP 里用 `common.browser.ensure_chrome_cdp` 拉起的 Chrome 会随 python 进程退出而关闭；
需要长驻时用 `Start-Process chrome.exe --remote-debugging-port=9222 --user-data-dir=...` 独立启动。

### 素材下载：飞书 CDN 只有 10~15KB/s，必须续传

`pdd/publish/feishu.py::_ResumableMedia` 给 `FeishuMediaClient` 套了一层 Range 断点续传：

- 断流（`ChunkedEncodingError: IncompleteRead`，requests 里**不属于** `ConnectionError`，
  所以公共实现的重试接不住）不再等于整单失败；
- 实测 12.3MB zip：第 1 轮断在 1.8MB，第 2 轮从 1.8MB 续到 12.3MB，约 15 分钟下完；
- 每 2MB 打一行进度日志（`步骤:素材下载中 6.0MB/12.3MB (49%) 14KB/s 第2轮`）。

### 登录（`pdd/login.py`）

| 模式（`--mode`） | 入口 | 说明 |
|------|------|------|
| `auto`（默认） | — | 有账号密码走 password；只给手机号走 sms；都没给就开页面等人操作 |
| `qr` | `pdd login --mode qr` | 点「扫码登录」页签，用拼多多 App 扫。**最省事** |
| `password` | `--account/--password` 或 `PDD_LOGIN_ACCOUNT/PASSWORD` | 填账号（可填手机号）+ 密码 → 点登录 → 弹图形验证码就截图走云码识别 → 若再弹**短信验证码**则用 `code_provider` 取码补上 |
| `sms` | `--phone` + 取码回调 | 部分账号/子账号有短信 tab |
| 复用 | 默认 | 有 Session 先打只读探针（`goodsMaterialInfo`，`goods_id=1`），有效直接用，不打扰浏览器 |
| Cookie | `--cookie "PASS_ID=..."` | 不开浏览器的口子，导入后立刻探针验证 |

**2026-12-01 实测登录页结构**（mms.pinduoduo.com/login）：

```
tab：扫码登录 | 账号登录
input[placeholder*="账号名"]   ← 账号名/手机号
input[type=password]           ← 密码
button:has-text("登录")         ← 登录
```

- 图形验证码是**点登录之后**才出现的第二道挑战，所以顺序是「填账号密码 → 点登录 → 有验证码就识别再点一次」。
- 新设备/异地登录还会要**手机短信验证码**（= 杰哥说的「手机号验证」）：`_apply_sms_verify` 会点发送、
  调 `code_provider()` 取码、填写并提交。取码直接复用公共包，与抖店 `doudian/browser/phone_login.py` 同一套：

```python
from common.sms import wait_sms_code              # MySQL 接码
from common.fnyunhao import wait_sms_code as fn   # 蜂鸟云号

from pdd.login import ensure_login
ensure_login(account="账号名", password="***", mode="password", code_provider=lambda: wait_sms_code())
```

登录成功后做的第一件事不是庆祝，而是**再探一次**：`PASS_ID` 存在不代表服务端认它
（历史上踩过「复制 Cookie 时被编码改坏，服务端直接 43001」的坑）。

### 上架入参（`task_params`，中文键）

直接吃飞书表 / 影刀变量那套字段名，不用先翻译：

| 键 | 说明 | 必填 |
|----|------|------|
| `商品标题` | 标题 | ✅ |
| `产品短标题` / `商品简称` | tiny_name |  |
| `完整类目` | 形如 `婴童尿裤>布尿裤/尿垫>布尿裤`（只按 `>` 分级，类目名里的 `/` 不拆） | ✅ |
| `cat_id` / `cat_ids` | 末级类目 ID / 四级 ID 数组 | ✅ 与上一行二选一 |
| `主图` / `主图路径` | 图床 URL 或本地路径；多张时第一张作主图 | ✅ |
| `详情图` / `详情图路径` | 进 `gallery` |  |
| `售价` / `市场价` | **按分**（`2990` = 29.9 元）；要按元给用 `售价元` / `市场价元` | ✅ |
| `库存` / `现货库存` | 库存 | ✅ |
| `重量克` | SKU 级克数；商品级 kg 由它换算（`500` → `0.5`） | ✅ |
| `cost_template_id` / `运费模板id` | 运费模板 |  |
| `发货时效秒` | 默认 `172800` |  |
| `品牌` | 走 `goods_properties` 的品牌属性；也可直接给 `goods_properties` 数组 |  |
| `goods_id` / `goods_commit_id` | 带上就跳过 `create_new`（幂等重试） |  |

金额为什么分两套键：裸键 `售价` 按分，是显式约定（和 `apps/jobs/pdd_publish.example.json` 一致）；
隐式判断（`>=100` 当分、否则当元）在批量场景会静默错价，所以不猜。

**飞书那条路只有一个键**：`to_pdd_task_params` 写进 task 的 `售价` 已经是「分」的 int
（由 `售价元` / 规格表「价格」按元 ×100 得来），到 `pipeline._money` 直接按 int 分透传，
不经过上面那套元/分推断。手写 job json 才需要关心 `售价` 是分、`售价元` 是元。

### 飞书取数 / 回写（**直接复用抖店的现成实现**，不重复造）

同一张「上架商品表」、同一批素材压缩包，所以 pdd 这边只做字段映射，取数全用现成的：

| 能力 | 复用的现成实现 | 位置 |
|------|----------------|------|
| 多维表鉴权 + 读写 | `common.feishu.BitableClient` | `common/feishu/` |
| 读商品 + 属性模板 + 规格模板 | `DoudianFeishuLoader.load_product_for_publish` | `doudian/publish/feishu/load.py` |
| 素材 zip 下载 + 解压 + 首图补齐 | `prepare_product_assets` | `doudian/publish/feishu/assets.py` |
| 附件下载（需 Bearer） | `common.feishu.FeishuMediaClient` | `common/feishu/media.py` |
| 回写上架状态 / 商品ID / 链接 / 时间 | `DoudianFeishuLoader.update_publish_status` | 同上 |
| 规格模板展开 | `process_products` | `doudian/publish/feishu/spec_process.py` |

pdd 侧只多两件事：`to_pdd_task_params`（抖店商品 dict → pdd 中文键）和价格/库存/重量换算。

```python
from pdd.publish.feishu import load_task_params, write_publish_result

rid, task = load_task_params("recXXXX", with_assets=True, asset_dir="pdd/.tmp/assets")
# task 里已经有：商品标题 / 产品短标题 / 完整类目 / 品牌 / 售价(分) / 库存 / 重量克 / 图片目录
report = publish_from_task_params(task)
write_publish_result(rid, report)      # 回写「上架状态/商品ID/商品链接/备注」
```

配置（优先 pdd 自己的键，缺了自动回落抖店，通常不用重配）：

```
PDD_FEISHU_APP_TOKEN / PDD_FEISHU_PRODUCT_TABLE   （回落 DOUDIAN_FEISHU_APP_TOKEN / DOUDIAN_FEISHU_TABLE_ID）
根 .env：FEISHU_APP_ID / FEISHU_APP_SECRET          （BitableClient 鉴权必需）
```

> 2026-12-01 本机实测：根 `.env` 里 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` 是空值，
> 所以真机拉表还没跑起来——填上这两个值就能直接 `python -m apps.pdd_publish --record-id ...`。
> 映射逻辑本身已用单测覆盖（`tests/test_pdd_pipeline.py::test_to_task_params_maps_doudian_product`）。

### 线上校验的实测结论（重要）

手机端商品页 `mobile.yangkeduo.com/goods.html?goods_id=X` 是**纯前端渲染壳**：
`goods_id=1`、`2`、真实商品都返回同一份 64KB HTML、标题都是「拼多多」。
所以：

- **HTML 不能作为在线证据**，`fetch_goods_page` 对壳页返回 `unknown` 并说明原因；
- 校验优先级改成「后台素材状态 > 页面壳」：有 `latest_material` → `submitted`（提交已落地），
  有 `online_material` → `online`，都没有 → `unknown`（不冒充结论）。

## 多账号：两个店铺同时跑（Cookie 实时保存更新）

一个 Chrome 只能登一个拼多多账号，所以「两个账号」= **两份 Session 文件 + 两个 Chrome 实例（两个调试端口）**。
本包把这两件事都收进 `pdd/session/`，业务侧只要一个别名：

```bash
# 账号 A（复用日常 Chrome 的登录态，拉一份 Cookie 落盘）
python -m pdd session import-cookie --account 哇爱-旗舰店 --cookie "PASS_ID=..." --set-default

# 账号 B（独立 Chrome 实例，端口 9223；窗口内扫码/账密登录一次）
python -m pdd session launch-chrome --account 哇爱-二店 --port 9223
python -m pdd session sync-browser --account "哇爱-二店=9223"

# 看两个号的状态（token 已脱敏）
python -m pdd session list
```

之后所有命令用 `--account` / `-A` 指定账号，两条业务链互不串号：

```bash
python -m pdd -A 哇爱-旗舰店 publish run --task-params-file task-a.json
python -m pdd -A 哇爱-二店   publish run --task-params-file task-b.json

# 两个账号各自消费自己店铺的队列（队列按 channel+shop 隔离，不冲突）
python -m apps.pdd_publish -A 哇爱-旗舰店 --loop --shop 哇爱旗舰店
python -m apps.pdd_publish -A 哇爱-二店   --loop --shop 哇爱二店
```

### 目录布局

```text
pdd/.pdd_sessions/            # 整目录已 gitignore（每个文件 == 一份可用凭证）
  accounts.json               # 索引：别名 → 店铺名 / 脱敏 token / Cookie 数 / 状态 / CDP
  哇爱-旗舰店.json             # 账号 A 的完整 Cookie（含 PASS_ID 原值）
  哇爱-二店.json               # 账号 B
.chrome_profiles/             # 多账号专用 Chrome 用户目录（已 gitignore）
  哇爱-二店/                   # 一个账号一个，避免和日常 User Data 抢锁
```

### Cookie 为什么能「实时」保存

三处机制配合，缺任何一环都会掉登录：

| 机制 | 实现 | 解决什么 |
|------|------|----------|
| 请求后置钩子 | `PddClient.request()` 的 `finally` 里比对 Cookie 指纹 | 服务端 / 浏览器滚动刷新 `PASS_ID` 后，本地文件立刻变成新值 |
| 指纹去重 | `cookie_fingerprint()` = 排序后 `name+value` 的 SHA-1 | 没变化就不写盘，批量跑批不会每个请求都做磁盘 IO |
| 原子写 + 锁 | 同目录临时文件 → `os.replace`；`O_CREAT\|O_EXCL` 锁文件 | 进程被调度器 kill 时不会留下半截 JSON；多进程同时刷同一账号不会互相截断 |

```python
from pdd import PddClient

client = PddClient(account="哇爱-旗舰店")   # 绑定 .pdd_sessions/哇爱-旗舰店.json
client.load_session()
data = client.api_post("/API_PATH", json_body={})   # 响应里的 Set-Cookie 立刻落盘
print(client.persist_count, client.persist_error)   # 落盘次数 / 最近一次失败原因
client.flush()                                      # 收尾兜底（防抖窗口内的待写内容）
```

`PDD_COOKIE_PERSIST_MS` 控制落盘防抖，默认 `0`（每次变化立刻写）。高频批量若磁盘 IO 成瓶颈，
调到 `2000~5000` 让写入合并——此时收尾的 `flush()` 就是保底。

### 浏览器 → 文件的持续同步（守护进程）

业务进程不产生新 `PASS_ID`，只有浏览器会刷新。所以让一个轻量进程持续「吸」：

```bash
# 两个账号一起守（空 CDP 端口/未登录的号只会记错误，不影响另一个）
python -m pdd session watch --account "哇爱-旗舰店=9222" --account "哇爱-二店=9223"

# 只跑一轮，适合塞进定时任务
python -m pdd session watch --once
```

守护逻辑要点：

- **合并而非覆盖**：浏览器可见的那部分 + 接口 `Set-Cookie` 新增的那部分都要留，
  否则「同步一次浏览器」会把 `SUB_PASS_ID` / `api_uid` 之类冲掉（`merge_cookies`）；
- **指纹不变不写**：文件 `revision` 只在真有变化时 +1，方便判断同步是否还在工作；
- **失败只记不抛**：某账号 CDP 挂了就往索引写 `last_error`，`session list` 能看到，另一个账号照常同步；
- 不带 `--account` 时，自动取索引里登记过 `cdp_url` 的账号（`launch-chrome` 会自动登记）。

### Session 文件（单账号兼容）

| 项 | 说明 |
|----|------|
| 默认路径（单账号） | `pdd/.pdd_session.json`（已 gitignore） |
| 多账号路径 | `pdd/.pdd_sessions/<渠道>_<店铺名>.json` |
| 结构 | `domain` / `api_base` / `token` / `cookies[]`，多账号版额外有 `shop_name` / `status` / `revision` / `updated_at` |
| token | 取自 Cookie `PASS_ID`；索引里只存脱敏值（前后 4 位） |
| 强校验 | `PASS_ID`（缺失直接报错，不写半残 Session） |
| 建议带上 | `SUB_PASS_ID`、`SUB_SYSTEM_ID`、`JSESSIONID`、`api_uid`、`mms_b84d1838` |
| 状态 | `active`（最近确认可用）/ `expired`（明确收到失效信号）/ `unknown`（还没验证） |

状态以 `accounts.json` 为准；`expired` 会同时写进 Session 文件，方便别的进程读文件就发现掉登录。

## 导入 Cookie

1. Chrome 登录 [拼多多商家后台](https://mms.pinduoduo.com/)
2. F12 → Network → 任一 `mms.pinduoduo.com` 请求 → 复制 **Cookie** 整段
3. 导入并查看：

```bash
# 单账号（兼容老用法）
python -m pdd session import-cookie --cookie "PASS_ID=...; SUB_PASS_ID=...; JSESSIONID=..."
python -m pdd session show

# 多账号（推荐）
python -m pdd session import-cookie --account 哇爱-旗舰店 --shop 哇爱旗舰店 --cookie "PASS_ID=..."
python -m pdd session list
```

CDP（可选，Chrome 需带调试端口启动）：

```bash
# .env: PDD_CHROME_CDP=http://127.0.0.1:9222
python -m pdd session import-browser
python -m pdd session import-browser --account 哇爱-二店 --cdp 9223
```

换账号 / 彻底失效时：

```bash
python -m pdd session clear                       # 单账号
python -m pdd session clear --account 哇爱-二店     # 多账号（删文件 + 索引条目）
```

### Cookie 条数决定能不能用（2026-12-05 实测）

导入后先数 `cookies` 有几条，**这比看 `status` 字段更准**：

```
pdd/.pdd_session.json              2 条 cookie   → 任何接口都回「会话已过期」
pdd/.pdd_sessions/哇爱-旗舰店.json  15 条 cookie  → 正常返回
```

少于 10 条基本就是复制的时候被浏览器折叠了（DevTools 的 Cookie 值太长会显示成
`…`），必须点开完整值再复制。

排查口诀：**报 `43001` / `success=false: 会话已过期` → 先数 cookie 条数，再看是不是
真的过期**。条数不够时重新导入比重登更快。


## 通用接口调试

先照抄 Network 面板的路径与参数，验证「Session + 请求头」这条路通不通；

```bash
python -m pdd api get  --path /API_PATH --param page=1 --param size=20
python -m pdd api post --path /API_PATH --json '{"a":1}' --out pdd/.tmp/api.json --full
```

需要 `anti-content` 的接口：从 DevTools 把该请求的 `anti-content` 值拷过来一次验证：

```bash
python -m pdd api post --path /API_PATH --json '{}' --anti-content "<粘贴抓包值>"
```

> `--anti-content` 只适合人工验证。批量/长期运行需要复现前端 JS（见「待办」第 2 项）。

## 图片素材上传（已跑通）

`galerie` 三段式直传，**只需 Session，不需要 anti-content**（实测见下）。

```bash
# 一步到位：打印最终图片 URL
python -m pdd gallery upload "D:\pics\a.jpg"

# 指定桶 / 落盘完整响应
python -m pdd gallery upload "D:\pics\a.jpg" --bucket mms-goods-image --out pdd/.tmp/upload.json --full
```

代码调用：

```python
from pdd import PddClient
from pdd.galerie import PddGalerie

client = PddClient()
client.load_session()
url = PddGalerie(client).upload_image("a.jpg")
print(url)   # https://pfs.pinduoduo.com/...jpeg
```

### 三步链路

| 步 | 接口 | 入参 | 出参 | 要不要 anti-content |
|----|------|------|------|---------------------|
| 1 | `POST mms.pinduoduo.com/galerie/business/get_signature` | `{"bucket_tag":"mms-goods-image"}` | `result.signature`（664 字符 base64url，半小时内过期） | **不要**（带上失效值反而 48143） |
| 2 | `POST file.pinduoduo.com/api/galerie/get_endpoint` | 同上 | `{"endpoint":"file.pinduoduo.com","endpoints":[...]}`（**无 success 包装**） | 不要 |
| 3 | `POST file.pinduoduo.com/v3/store_image` | multipart：`upload_sign` / `image` / `pic_operations` | `{"url":"https://pfs.pinduoduo.com/...jpeg","width","height","size","etag","processed_urls"}` | 不要 |

要点：

- **主站鉴权，文件域收图**。step1 在主站（吃登录态），step2/3 在 `file.pinduoduo.com`，只认 `upload_sign` 这个一次性令牌。
- **签名短命**：`signature` 半小时内过期（`48005 签名已过期，请重试`），三步必须连着跑，不要缓存复用。
- **响应形态不统一**：step2 是裸对象（没有 `success` / `result`），step3 顶层直接放 `url`，代码都做了兼容解析。
- **`pic_operations` 是七牛 DSL**：默认 `imageMogr2/format/jpeg/quality/80|imageView2/2/w/2000/h/2000`，即统一转 JPEG（质量 80）+ 最长边 2000px。实测 16855 字节 PNG → 3963 字节 JPEG。
- **multipart 要删默认头**：`client` 默认带 `content-type: application/json`，上传时必须传 `headers={"content-type": None}` 让它去掉，否则 requests 不会生成 boundary。

### anti-content 的真实情况（2026-11-26 实测）

反直觉但已复现两次：**`get_signature` 不带 `anti-content` 直接通过；带一个已失效的值则返回 `48143 非法请求`。**

| 请求 | 结果 |
|------|------|
| 带抓包 anti-content（新鲜） | success |
| 带抓包 anti-content（10 分钟后） | `48143 非法请求` |
| **完全不带 anti-content** | **success** |
| 带 anti-content 但 `x-visit-time` 换成当前时间 | `48143 非法请求` |

所以当前的实现策略是「**默认不带**」。`pdd/anti_content.py` 保留了三元组对象与
DevTools 解析，只在某些未来接口确实强制要求时由调用方显式注入：

```bash
python -m pdd gallery upload a.jpg --anti-file pdd/.tmp/curl.txt   # 从 Copy as cURL 解析
```

三元组（`anti-content` / `x-visit-time` / `referer`）必须来自同一次请求，缺一或错配即 48143。

## 商品素材信息（只读，已跑通）

商品编辑页打开时会调它：读这个商品当前挂的素材 + 审核状态。

```bash
python -m pdd material goods --goods-id 1034684938328
python -m pdd material goods --goods-id 1034684938328 --type 2 --full
```

```python
from pdd import PddClient
from pdd.material import get_goods_material

client = PddClient(); client.load_session()
mat = get_goods_material(client, 1034684938328)
print(mat.has_material, mat.latest_material, mat.check_status, mat.check_comment)
```

**接口**：`POST mms.pinduoduo.com/giraffe/mms/material/goodsMaterialInfo`
**入参**：`{"goods_id": <int>, "type": <int>}` —— 两个都必填，缺一个报 `3000000 参数校验失败`
**要不要 anti-content**：不要（实测不带直接过）

**出参**（实测）：

```json
{"success": true, "error_code": 1000000, "error_msg": null,
 "result": {
   "latest_material_id": 56686815968,
   "latest_material": "https://img.pddpic.com/mms-goods-image/2026-11-26/<uuid>.png.a.jpeg",
   "check_status": 0,
   "check_comment": null,
   "online_material": null
 }}
```

| 字段 | 说明 |
|------|------|
| `latest_material_id` | 最新提交的素材 ID，换素材后会变 |
| `latest_material` | 最新素材的 **CDN** 地址（`img.pddpic.com`，与上传入口 `pfs.pinduoduo.com` 不是同一个域）。后缀 `.png.a.jpeg` = 原图 PNG 已被平台转码成 JPEG |
| `check_status` | 素材审核状态。实测 `0` = 待审/未出结果（推断，待更多样本） |
| `check_comment` | 审核意见，未通过时是原因文案 |
| `online_material` | 已上线素材地址；`null` = 还没生效到线上 |

**空结果不报错**：`goods_id=0` / `1` / 不存在的 ID / `type` 不是该商品的素材位，都返回全 `null` 的 `result`（或 `result: null`），HTTP 与业务码都是成功。调用方用 `has_material` 判断，别靠异常区分。

**`type` 语义未确认**：实测同一商品 `type=1` 有数据、`type=0/2/3/4/5` 全 null，推断是「素材位」编号。等有更多商品的样本再补表。

### 素材全流程

```text
上传图片（pdd.galerie）→ 拿图片 URL → 提交到商品 → 查 pdd.material 看审核状态
```

`galerie` 只管把图存进对象存储；这个接口告诉你某个商品现在挂的是哪张、审没审过。

## anti-content：从浏览器「借」一份（不用自己逆 JS）

`anti-content` 是前端现算的密文，服务端与 Cookie/UA/时间戳一起校验。
自己实现算法成本高、随发版就废；本包改成**采集 + 缓存**：

```bash
python -m pdd anti capture          # 从已登录 Chrome 采一份（约 3 秒）
python -m pdd anti capture --force  # 忽略缓存强制重采
python -m pdd anti show             # 看缓存摘要（不打印密文全文）
python -m pdd anti clear            # 删缓存
```

实现（`pdd/anti_content.py::capture_via_cdp`）：

1. Playwright 附着 `PDD_CHROME_CDP`（默认 9222），新开后台页签打开
   `mms.pinduoduo.com/goods/list`；
2. 页面自己会发几十个 XHR，每个都带 `anti-content`——监听请求头抄下来；
3. 连同该请求的真实 `user-agent` / `referer` 一起存进
   `pdd/.tmp/.anti_content.json`（**已 gitignore**，等同临时凭证）；
4. 默认 **8 分钟**内复用（`DEFAULT_ANTI_TTL_MS`），过期自动重采。

`PddClient.ensure_anti()` 是业务侧入口：缓存新鲜就用缓存，否则现采。
`PddClient(account=...)` 的查询类调用（`goods list` / 上下架 / 素材中心）会自动走它。

**谁需要它、谁不需要**（实测）：

| 接口族 | 例子 | 要不要 anti-content |
|--------|------|---------------------|
| `glide/*` 上架主链路 | create_new / edit / submit / commitList / commitDetail | **不要** |
| `vodka/*` 商品操作 | goodsList / onSale / offSale / batchOnSale / antiRisk | **要** |
| `giraffe/*` 素材中心 | queryByGoods / material/create | 要（带上更稳） |

所以主上架链路依旧是「纯 HTTP、不开浏览器」；只有列表/上下架这类运维操作依赖采集。

### 54001 / 网络繁忙 / SSL EOF 的处置

实测这三种都出现过，全部**无业务副作用**，所以 `PddClient` 会按
`PDD_RETRY_BACKOFF_MS`（默认 `2000,5000,12000` 毫秒）退避重试：

- `54001 操作太过频繁` / `40002` / 「网络繁忙，请不要频繁操作」→ 限流类，
  重试前还会**强制重采一份 anti-content**（有时候不是频率问题，而是手上这份凭证已被消耗）；
- `SSLError: UNEXPECTED_EOF_WHILE_READING` / 连接重置 → 网络层，同样重试，
  耗尽后统一抛 `PddApiError`（文案带「网络层失败」）；
- 参数错误（`4000000` 等）**绝不重试**——重试只会把同一个错打更多次。

## 素材中心：type 枚举与「短标题」（解 1000132）

素材位编号是**权威枚举**（商品编辑页 JS 模块 `SgsJ`），不是猜的：

```text
MATERIAL_TYPE:          WHITE=1  MAIN=2  LONG=3  TITLE=4  SCENE=5  MODEL=6  TRANSPARENT=7
MATERIAL_CHECK_STATUS:  AUDITING=1  PASSED=2  REJECTED=3
                        APPEAL_AUDITING=101  APPEAL_PASSED=102  APPEAL_REJECTED=103
                        SPOT_AUDIT_REJECTED=201
```

与素材中心列表的 `type_list=[1,3,4,5,7,6]` 完全自洽（默认不查 `MAIN=2`）。

| 动作 | 接口 | 请求体 |
|------|------|--------|
| 列表 | `POST /giraffe/mms/material/queryByGoods` | `{page,page_size,type_list,order_by,is_onsale,sold_out}` |
| 写入 | `POST /giraffe/mms/material/create` | `{goods_id,type,content,source:4}` |
| 删除 | `POST /giraffe/mms/material/delete` | `{id}` |

```bash
# 看某商品的素材位（type/名称/审核状态/内容）
python -m pdd -A 哇爱-旗舰店 material query --goods-id 1037161564602

# 写短标题（8~20 个字符）
python -m pdd -A 哇爱-旗舰店 material short-title --goods-id 1037161564602 --title "孕妇产妇专用卫生巾"
```

### 1000132 的真相（2026-12-02 实测）

`commit/submit` 报 `1000132 素材中心短标题长度需介于8~20个字` 时：

- 改 `edit` 请求体里的 `tiny_name` **无效**（历史结论，已再次验证）；
- 真正被校验的是**素材中心那条 `type=4` 的记录**；
- `POST material/create {goods_id, type:4, content:"8~20 字", source:4}` → 返回素材 ID，
  回查 `queryByGoods` 能看到 `type=4 type_name=短标题 check_status=1(审核中)`。

所以「短标题」不是图片位（`type=7` 是**透明图**，用文本写会报「图片格式不符」）。

**当前处置（2026-12-07 起）**：业务已确认**拼多多不上短标题**，所以 pipeline
**不写** `type=4`，也**不再**保留「报 1000132 就自动补写重试」的兜底（那条兜底过去
用 `if "1000132" not in str(exc)` 判错误码，而 `CommitError` / `PddApiError` 都没重写
`__str__`，`str(exc)` 只有 `接口返回 success=false: {error_msg}`，判据恒真 → 分支永远
进不去，属于死代码，已删）。真报 1000132 时按 `ERROR_HINTS[1000132]`：**联系类目运营**
确认该类目是否强制短标题；确认要，就走人工——后台「商品素材」页补一次短标题，或用
`copyGoodsCommit` 从**同店已带短标题**的在售商品克隆。

`material` 子命令（`python -m pdd material short-title --goods-id … --title …`）仍然可用，
是给人工排查/验证用的，不在上架主链路上。

> 注意时序：**新建壳商品**刚 `save` 完时，素材中心那条记录可能还没生成，
> `material/create` 会回 `40002 操作太过频繁` / 「商品不存在」——这也是不做自动补写的
> 原因之一：平台异步建行，客户端补不出来，白等。

## 多 SKU 规格：类目规格名 + 自定义规格值

拼多多多 SKU 要求 `skus[].spec` 是对象数组，`parent_id` **不能自己编**，必须来自类目模板：

| 用途 | 接口 | 请求体 |
|------|------|--------|
| 规格名列表 | `POST /glide/v2/mms/query/spec/name/list` | `{cat_id}` |
| 规格组登记（幂等） | `POST /glide/v2/mms/query/spec/by/name` | `{parent_id, name, cat_id}` |

实测 `cat_id=15396`（湿巾）返回 34 个规格名：款式(1218) / 组合(2774) / 尺寸(1216) / 型号(1473) …

规格值允许**商家自定义**（前端 `spec_id: 0, is_custom: 1`），所以不需要「规格值列表」接口：
名取类目模板，值用业务表里的文案即可。

```python
from pdd.spec import list_spec_names, parse_spec_selections, build_spec_combinations

names = list_spec_names(client, cat_id=15396)          # 34 个规格名
selections = parse_spec_selections(task, names)         # 从「规格参数N-名称/选择」解析
combos = build_spec_combinations(selections)            # 笛卡尔积，每组 = 一条 sku.spec
```

业务表两种写法都吃（`pdd/spec.py::parse_spec_selections`）：

```text
规格参数1-名称 = 尺寸      规格参数1-选择 = S,M,L
规格参数2-名称 = 款式      规格参数2-选择 = A款,B款
# 或
specs = [{"名称": "尺码", "选择": "M,L"}]        ← 「尺码」会自动映射到「尺寸」
```

pipeline 会自动启用：`build_draft_from_task_params(..., client=cli)` 时，
只要有规格字段就生成多 SKU，否则保持单 SKU。

### 同名规格不同 id（2026-12-05 实测）

`cat_id=23205` 返回 34 个规格名，其中**同名但 id 不同**的必须注意：

```
颜色：[1215, 27205, 3852]   ← 3 个 id 都叫「颜色」
尺寸：[1216, 24930, 3302]   ← 3 个 id 都叫「尺寸」
```

`pdd/spec.py::match_spec_name()` 按名字精确匹配取**第一个**（1215 / 1216，都是
`is_recommended=true` 的推荐项）。选错 id 提交直接 `4000000`。

业务上只写「颜色」时用推荐项即可；要精确控制就在配置里钉死 id。

`active_goods_num` 字段一直是 `null`，`key` 一直是 `"type1"`，两个语义未知。

### 每个 SKU 的四个独立字段

生成多 SKU 时，以下几项**逐 SKU 独立**，必须从飞书「规格模板_list」的**同一行**取，
不能靠推算，也不能按总数均分：

| 字段 | 飞书来源 | 说明 |
|---|---|---|
| `out_sku_sn` | `聚水潭_编码` | **每 SKU 独立编码**，不是主编码加 `-2/-3` 后缀 |
| `quantity_delta` | `现货库存` | 各组合实际库存 |
| `thumb_url` | `规格图` | 每组合自己的图 |
| `weight` | `重量克` 或按倍率 | int，**克** |

飞书表结构：一行 = 一个规格组合。

```python
"规格模板_list": {
  "k1": {"规格参数1_选择": "款式A", "规格参数2_选择": "红色",
         "聚水潭_编码": "PDD-A-RED-001", "现货库存": 300, "规格图": "https://..."},
}
```

**实现**：`pipeline._spec_row_index(task, width)` 把这张表建成「取值元组 → 规格行」
索引，`_build_multi_skus` 用 `tuple(sv.spec_name for sv in combo)` 回查填充。

早期版本没回查，导致编码全空、库存靠均分、规格图缺失。库存为 `0` 是有效值，
判断要用 `row_qty not in (None, "")` 而不是 `if row_qty`。

## 图片桶与两个域名（踩过的坑）

`galerie.py` 里已有四个桶常量：

| 用途 | bucket_tag | 上传返回的域名 |
|------|-----------|----------------|
| 商品主图 / 白底图 | `mms-goods-image` | `pfs.pinduoduo.com/...` |
| 素材中心素材图 | `mms-material-img` | **`img.pddpic.com/mms-material-img/...`** |
| 详情图 | `detail` | `video5.pddpic.com/...` |
| 视频 | `video` | 同 detail 域族 |

**关键结论**：`pfs.pinduoduo.com` 是上传入口地址，`img.pddpic.com` 才是图片 CDN。
凡是「把图挂到某处」的接口（`material/create`、`batchCreateMaterial`）只认
**已登记在图片空间/CDN 上的地址**——传 pfs 地址会回
「图片不存在，请通过拼多多商家后台上传商品素材图片」。用 `mms-material-img` 桶上传
拿到的 `img.pddpic.com` 地址才能被接受。

## 建壳发布也能跑：详情图其实在 `gallery` 里（2026-12-02 真机打通）

之前所有「详情图字段找不到」的结论都是错的。真相很朴素：

> **`gallery` 是统一图库，靠 `type` 区分——`type=1` 主图（轮播）、`type=2` 详情图。**

```json
"gallery": [
  {"url": "https://img.pddpic.com/mms-goods-image/.../main.jpeg",   "type": 1, "file_id": null},
  {"url": "https://img.pddpic.com/mms-goods-image/.../detail1.jpeg","type": 2, "file_id": null},
  {"url": "https://img.pddpic.com/mms-goods-image/.../detail2.jpeg","type": 2, "file_id": null}
]
```

真机结果（全新建壳，非克隆）：

```
upload_images  count=2
create_new     goods=1037188596330 commit=207731937932
build_body     fields=157 gallery=2
save           result: true
submit         success: true        ← 之前必挂的「详情图 1-100 张」直接过了
```

### 之前为什么撞墙（全部已排除）

| 写法 | 结果 |
|------|------|
| `goods_desc = '<p><img src=…/></p>'` | 被忽略（`goods_desc` 其实是**纯文本**商品描述） |
| `detail_gallery = [{url,width,height,type:2}]` | 被忽略（服务端派生的只读字段） |
| 商详 `decoration/commit/save` 写 21 个图片楼层 | 保存成功、回读也在，但 submit 不认 |
| **`gallery` 里带 `type:2` 的元素** | ✅ 生效 |

另外三条配套规则（都是真机报错逼出来的）：

1. **主图第一张也要放进 `gallery`（type=1）**——只设 `image_url` 不够，否则报
   「商品轮播图数量必须在1-20张之间」；
2. **`cost_template_id`（运费模板）必填**，否则报「请选择配送地区」；
3. **`goods_properties` 要给完整六件套**（`template_pid` / `template_module_id` / `ref_pid` /
   `pid` / `vid` / `content`），只拼一条品牌会报 `600123 属性[品牌]校验错误`。
   同店同类目的完整数组可以从在售商品 `on_shop/detail` 取，改 `content` 复用。

### 现行路径选择

| | 建壳（默认，推荐） | 克隆（同款铺货用） |
|---|---|---|
| 适用 | **不同类目 / 不同图 / 不同属性**的真实商品 | 与源商品同款，只改名改价 |
| 详情图 | `gallery` 的 `type=2` 用于提交校验，详情页楼层按开关调用装修接口保存 | 继承源商品 |
| 类目属性 | 给完整 `goods_properties` | 继承 |
| 真机 | ✅ goods=1037188596330 | ✅ goods=1037177572723 |


## 备选路径：克隆 → 局部更新 → 提交（同款铺货用）

以下是 2026-12-02 对同款铺货的实测。克隆路径用局部更新保留源商品的详情图，整包 `edit` 可能覆盖继承的数据。新建商品现可直接使用上文的 `gallery` 和详情装修路径。

```text
① copyGoodsCommit          从在售商品克隆 → 详情图/素材中心短标题/图片全部继承
② update_goods_commit_info 局部更新标题 / 价格三档 / 库存（不碰详情图）
③ commit/submit            只传 {goods_id, goods_commit_id}，服务端按草稿已有数据提交
```

真机结果（2026-12-02）：

```
copy_goods_commit  → goods=1037177572723  commit=207729483837
update_commit_info → result: true
submit             → success: true
```

用法：

```bash
python -m pdd -A 哇爱-旗舰店 publish run --task-params-file task.json \
    --clone-from 1037162470755 --clone-commit-id 207726723743
```

```python
from pdd.publish.pipeline import publish_by_clone, PublishOptions

report = publish_by_clone(
    {"商品标题": "…", "cat_id": 15396, "售价": 2990, "市场价": 4990, "库存": 200, "重量克": 300},
    options=PublishOptions(clone_from=1037162470755, clone_commit_id=207726723743),
)
# report["steps"] = copy_goods_commit / update_commit_info / submit
```

要点：

- **源商品要选在售的**（草稿箱里的克隆不了）；同一个源连续克隆会回
  「该商品已被新建过,请勿连续新建」，隔一会儿或换一个源即可；
- **`clone_commit_id` 建议给**：不带偶尔回 HTTP 500。查法见下；
- 克隆体继承源商品的类目，所以 `task_params` 里的 `cat_id` 要和源商品同属一个末级类目；
- 价格/库存走局部更新，**不会**像整包 `edit` 那样把详情图清零。

### 查在售商品的 goods_commit_id

```bash
python - <<'PY'
from pdd.client import PddClient
c = PddClient(account="哇爱-旗舰店"); c.load_session()
d = c.api_post("/glide/v2/mms/query/commit/on_shop/detail", json_body={"goods_id": 1037162470755})
print(d["result"]["goods_commit_id"])
PY
```

`POST /glide/v2/mms/query/commit/on_shop/detail {goods_id}` 返回**在售商品的完整提交详情
（174 个字段，比草稿骨架多 17 个）**，其中 `detail_gallery` 的真实形态是：

```json
[{"url": "https://img.pddpic.com/mms-goods-image/....jpeg.a.jpeg",
  "width": 1200, "height": 1200, "type": 2, "source": null, "status": null,
  "video_url": null, "file_id": null}]
```

注意 `goods_desc` 在这里是**纯文本**（商品描述文案），不是详情图载体——
这也解释了为什么往 `goods_desc` 写 `<img>` 对 submit 的详情图校验无效。


### 端到端验证（2026-12-02，走调度入口）

```bash
python -m apps.pdd_publish -A 哇爱-旗舰店 \
  --task-params-file pdd/.tmp/task-clone.json \
  --clone-from 1037159690695 --clone-commit-id 207726274420 --no-verify --skip-login
# 步骤:上架结束 goods_id=1037177690401 submitted=True
# "ok": true
```

真机连续发布成功三笔：`1037176032517`（最小 body）、`1037177572723`（clone+改名+改价）、
`1037177690401`（apps 入口端到端）。

> **踩过的坑（已修）**：`apps.pdd_publish` 把 `PddClient` 直接传给
> `publish_from_task_params`，而后者「传了 client 就不再 load_session」——
> 于是跑批一路报「会话已过期」。现在 apps 侧在调用前显式 `load_session()`。
> 另一个坑：抽屉里的 Session 文件曾被写成只剩 1 个 Cookie（jar 被清空后回写了一个
> `api_uid`），现在 `PddClient.save_session()` 会比对磁盘数量，骤减就**拒绝覆盖**并记
> `persist_error`。

## 改价 / 改库存

```bash
python -m pdd -A 哇爱-旗舰店 goods price \
    --goods-id 1037170921406 --commit-id 207728323726 --cat-id 19301 \
    --price 3990 --group-price 2990 --market-price 4990 --quantity 200
# → {"ok": true, "result": true}
```

走 `update_goods_commit_info`（局部更新）。三个价格字段的关系（平台硬规则）：

```
group_price(拼单价) > 0
price(单买价)       ≥ group_price + 100 分
market_price(参考价) > price
```

> 已提交审核/已上架的商品处于「编辑驳回 / 审核中」状态时会回
> `600114 商品编辑驳回状态, 不能更新商品`——这是状态问题，不是参数问题。

## 商品管理：列表 / 草稿单 / 上下架 / 改价

## 商品管理：列表 / 草稿单 / 上下架 / 改价

```bash
# 在售列表（vodka，需要 anti-content）
python -m pdd -A 哇爱-旗舰店 goods list --size 20
python -m pdd -A 哇爱-旗舰店 goods list --keyword 湿厕纸 --onsale 1 --json

# 草稿/提交单列表（glide，不需要 anti-content）—— 我们自己建的商品在这里最准
python -m pdd -A 哇爱-旗舰店 goods commits --length 10

# 上架前置校验（只读）/ 上下架
python -m pdd -A 哇爱-旗舰店 goods check --goods-id 1037161564602
python -m pdd -A 哇爱-旗舰店 goods onsale  --goods-id 1037161564602
python -m pdd -A 哇爱-旗舰店 goods offsale --goods-id 1037161564602
python -m pdd -A 哇爱-旗舰店 goods batch-onsale --goods-id 1037161564602 1037159690695
```

代码调用：

```python
from pdd import PddClient
from pdd import goods_admin as ga

client = PddClient(account="哇爱-旗舰店")
client.load_session()

page = ga.list_goods(client, size=10)            # 需要 anti（会自动采）
for g in page.items:
    print(g.goods_id, g.price_min_yuan, g.quantity, g.goods_name[:16])

ga.onsale(client, 1037161564602)                 # 先 antiRisk/verify 再 pc/onSale
ga.batch_offsale(client, [1037161564602])        # batchOffSale {goodsIds: [int]}
```

字段名坑（两套风格混用就是 400）：

| 接口族 | 商品 ID 字段 | 分页字段 |
|--------|-------------|----------|
| `vodka/*` | `goodsId` / `goodsIds`（驼峰，前端 `parseInt` 过） | `page` / `size` |
| `glide/*` | `goods_id` / `goods_commit_id` | `start` / `length`（Redux-Table 风格） |

**改价**（`glide/v2/mms/price/adjust/adjust_in_list`）已封装但参数结构尚未逐项真机确认：
常规调用给 `price` / `group_price`（分），或 `raw_body=` 直接透传抓包整包。
改价成功后要记下返回的新 `goods_commit_id`——后续 submit 必须用它。

## 多账号并发：一个进程跑两个店

单号消费：`python -m apps.pdd_publish -A 哇爱-旗舰店 --loop --shop 哇爱旗舰店`。
两个店要一个进程时，用**多账号并发**（每个账号一个线程，各自独立的 Cookie 罐与网关连接）：

```python
from pdd.queue import run_multi_account_loop

result = run_multi_account_loop(
    [
        {"alias": "哇爱-旗舰店", "shop": "哇爱旗舰店"},
        {"alias": "哇爱-二店",   "shop": "哇爱二店", "consumer": "pdd-auto-b"},
    ],
    wait_seconds=5,
    exit_when_empty=True,      # False = 持续轮询
    max_tasks=10,
)
print(result["ok"], {k: len(v["reports"]) for k, v in result["accounts"].items()})
```

也可以走任务入口（`payload.accounts`）：

```bash
python -m apps.pdd_publish --multi
# 或调用 run(payload) 时给：
# {"accounts": [{"alias": "哇爱-旗舰店", "shop": "哇爱旗舰店"}, ...], "exit_when_empty": true}
```

设计要点：

- 队列本身按 `channel+shop` 隔离，两个线程不会抢同一批任务；
- 一个账号抛错只记在自己那份结果里（`accounts[alias]["error"]`），不影响另一个；
- 并发模式下**不在线程里开浏览器登录**（会互相抢 Chrome 用户目录）——
  登录用 `pdd login` 或 `session watch` 单独做。

## 商品提交（模块说明与协议细节）

模块 `pdd/publish/commit.py`，CLI `python -m pdd publish {save,submit}`。

### 两个接口的分工（实测）

| 接口 | 语义 | 严格度 | 实测结果 |
|------|------|--------|----------|
| `POST /glide/mms/goodsCommit/action/edit` | 保存草稿 | 宽松 | ✅ **真机跑通**，157 字段整包提交 `success: true` |
| `POST /glide/v2/mms/edit/commit/submit` | 正式发布 | 严格 | 逐项校验，当前卡在 `600123` |

**关键结论：`edit` 对 `validate_message` / `validate_message_v2` / `crawlerInfo` 零校验。**
四组对照（全用抓包值 / 全清空 / 留其一）全部 `success: true`。保存草稿这条链路
**纯 HTTP 就能跑，不需要浏览器、不需要复现 anti-content**。

### 三条硬约束（写错就是 4000000）

1. **`gallery` 是对象数组** `[{"type": 1, "url": "..."}]`，`type` 必须是整数且 ≥1。
   字符串数组直接 4000000；`type: "jpg"` 也 4000000；`type: 0` 报「最小不能小于1」。
2. **单 SKU 的 `skus[].spec` 必须留空**。填中文规格名直接 4000000。
3. **金额用分（整数）**，同时写 `*_in_yuan`（元字符串）且必须对齐。`GoodsDraft` 只收分，模块自动换算。

模块里 `_check_body()` 会在发请求前拦下这三类错误，省一次网络往返。

### 真机实测记录（2026-12-01）

| 环节 | 结果 |
|------|------|
| 登录（CDP + Cookie 落盘） | ✅ `python -m pdd login` → `mode=reuse` / `browser-login`，探针 ok |
| 图片直传（本地图 → galerie） | ✅ 拿到 `pfs.pinduoduo.com/...jpeg` |
| `create_new` | ✅ 拿到 goods_id / goods_commit_id |
| `save`（edit，157 字段） | ✅ `result: true` |
| `submit`（v2 submit） | ❌ `1000132 素材中心短标题长度需介于8~20个字` |

**1000132 的排查结论（已排除的可能）**：把 `tiny_name` 依次设成 5/6/7/8/9/10/11/12/13/19/20 个字、
把 `goods_name` 缩到 11 个字、把 `goods_name_prefix` / `name_prefix` / `title_recommend` 都填上，
**全部仍然报 1000132**，且 `save` 一律成功——说明这个校验读的不是 `edit` 请求体里的
`tiny_name`，而是**素材中心（商品素材页）里那条记录的短标题**：

- `giraffe/mms/material/queryByGoods`（我们这条新商品）返回 `total: 0` —— 素材中心没有记录；
- 素材中心页的更新接口是 `giraffe/mms/material/create`（`{goods_id, type, content, source:4}`），
  直接用 API 调会返回 `40002 操作太过频繁`（该接口有额外前置，尚未收编）；
- `copyGoodsCommit`（从在售商品克隆、继承素材/短标题）报 `600101 记录已过期`——源提交单
  `207241338050` 是 11-26 的，已失效。

**下一步（任选其一，已按性价比排序）**：

1. **后台补一次短标题**：商品管理 → 商品素材 → 给测试商品加短标题（8~20 字符，即 4~10 汉字），
   然后 `python -m pdd publish run --task-params-file ... --skip-login` 直接提交；同时对比该次
   请求，即可确定短标题到底是哪个字段。
2. **抓一次 UI 提交包**：用包内 `pdd publish run --dry-run` 或应用入口 `--no-submit` 保存测试草稿后，在后台提交时抓 `commit/submit` 的 body
   与我们的做 diff，差异字段就是短标题来源。
3. **收编素材中心写接口**：把 `giraffe/mms/material/create` 的前置（暂定为 anti-content / 页面上下文）
   补齐，实现「API 自己写短标题」。

## 商品发布（三步全链路已跑通）

```
create_new → save（edit）→ submit（v2 commit/submit）
   拿商品 ID      填内容并保存          正式发布
```

**2026-11-26 真机实测：全新商品 `1034788762015` 三步全部 `success: true`，纯 HTTP，不需要浏览器、不需要复现 anti-content。**

| 步 | 接口 | 请求体 | 响应 |
|----|------|--------|------|
| 1 | `POST /glide/v2/mms/edit/commit/create_new` | `{}` | `{goods_id, goods_commit_id, goods_sn}` |
| 2 | `POST /glide/mms/goodsCommit/action/edit` | 157 字段整包 | `{"success": true, "result": true}` |
| 3 | `POST /glide/v2/mms/edit/commit/submit` | 同一份 157 字段 | `{"success": true, "result": {"is_unpaid_mall_has_no_commit": false, "goods_lock_list": null, "if_mall_wait_audit": false}}` |

### 用法

```bash
# 1) 申请商品 ID
python -m pdd publish create
# → goods_id=1034788762015  goods_commit_id=207241338050

# 2) 保存草稿
python -m pdd publish save --goods-id 1034788762015 --commit-id 207241338050 \
  --name "婴儿布尿裤 可洗透气" --cat-id 19301 --cat-ids 19298 19299 19301 0 \
  --image <图片URL> --price 200 --market-price 201 --quantity 2000 --weight 0.5

# 3) 正式发布
python -m pdd publish submit --goods-id ... --commit-id ... --name ...
```

```python
from pdd import PddClient
from pdd.publish.commit import create_goods, GoodsCommit, GoodsDraft, Sku, GalleryImage

client = PddClient(); client.load_session()
created = create_goods(client)                      # ① 拿 ID
gc = GoodsCommit(client)
draft = GoodsDraft(goods_id=created.goods_id,
                   goods_commit_id=str(created.goods_commit_id), ...)
gc.save(draft)                                      # ② 保存
gc.submit(gc.body_of(draft))                        # ③ 发布
```

### 关键发现

**`goods_commit_id` 返回是 int，提交要 str。** `create_new` 返回 `207241338050`（数字），
而 `edit` / `submit` 的请求体里服务端按字符串收（抓包为 `"207229071365"`）。
`GoodsDraft` 会自动 `str()`，直接把 int 传进去即可。

**`600123 属性[品牌]必填` 不是属性写错，是商品状态异常。** 之前那个商品
`1034730300956` 被反复的空壳提交搞成驳回态，最终连 `edit` 都报
`600114 商品编辑驳回状态, 不能更新商品`。换成 `create_new` 现造的新商品，
**同样的属性配置直接发布成功**。所以遇到 600123 先换新商品重试。

**`validate_message` / `validate_message_v2` / `crawlerInfo` 三步全程不带也能过。**
两份抓包里这两个 validate 值完全相同（内容却从空壳变成完整商品），进一步
证明它们不是内容指纹。

### 与「可发布」抓包的字段差异（已对齐）

对比两份真实抓包（空草稿 157 字段 / 可发布 157 字段），字段集合只差一处删除新增，
但**类型**有 4 处不同，全部已在 `_template.py` 与 `commit.py` 里对齐：

| 字段 | 空草稿 | 可发布 | 说明 |
|------|--------|--------|------|
| `weight`（商品级） | `""`（str） | `0.5`（**float**） | 单位 **kg**；`skus[].weight` 是 int **克**（`500`），两级不同 |
| `skus[].spec` | `""`（str） | `[{parent_id, parent_name, spec_id, spec_name, is_custom}]`（**list[dict]**） | **单 SKU 用空字符串，多 SKU 用对象数组**，填错就是 4000000 |
| `gallery[]` | `[]` | `[{url, type:1, file_id:null}]` | 元素多一个 `file_id` 字段 |
| `title_keywords` | `[]` | `[{keyword, source, hot, rk, bad_keyword, good_tag_desc, bad_tag_desc}]` | 标题关键词，可由平台推荐回填 |

字段集合变化：

- 删除：`prefillWhitePic`
- 新增：`decorationPreview`（商品装修预览地址，带 `_oak_decoration_token`）

其它语义差异：

- `check_status`：`9`（草稿）→ `0`（可发布）
- `is_auto_save`：`false` → `true`
- `is_default_template_id`：`0` → `1`
- `shipment_limit_second_origin_value`：`0` → `172800`（与 `shipment_limit_second` 同步）
- `groups.regular_limit`：`""` → `null`
- `cost_template_error`：`""` → `null`

**`validate_message` / `validate_message_v2` 两份抓包值完全相同**（`ded01a4c…` /
`bd677231…`），而商品内容全变了。这彻底证明它们不是内容指纹，进一步支持
「服务端不校验」的结论。

### 组装结果一致性验证

用模块的 `GoodsDraft` 重建可发布请求体，与抓包逐字段对比：

```
组装字段数 = 157   抓包字段数 = 157
字段集合一致: True
非预期差异 0 处
```

除「必然是动态的」字段（`crawlerInfo` / `service_time` / `decorationPreview` /
`title_keywords` 等）外，其余 149 个字段逐字节一致。

### 真机提交遇到的商品状态错误

```
save   → 600114 商品编辑驳回状态, 不能更新商品
submit → 610003 请先保存草稿再提交
```

`600114` 是**商品级状态问题**，不是请求体问题：该商品已被审核驳回，接口层面
无法解除，需要在商家后台重新编辑提交一次。`610003` 是 `submit` 的前置条件——
必须先 `save` 成功。

换一个状态正常的商品（在售或新建草稿）即可继续验证。

### 正式发布卡在哪

```
submit → 600123 属性[品牌]校验错误：该属性必填，需在编辑页确认后重新提交
```

四种 `goods_properties` 写法全部同样报错：

| 变体 | 结果 |
|------|------|
| 原样 5 条（4 条 content 为空） | 600123 |
| 只留品牌 1 条 | 600123 |
| 品牌 `value` 也填品牌 ID | 600123 |
| 5 条全部填 content | 600123 |

「需在编辑页确认后重新提交」说明**品牌属性和页面交互绑定**，不是填字段能过。
这才是浏览器实体方案真正的价值所在——不是取签名（那个不必需），而是**在页面上完成属性点选**。

下一步两条路：

1. **页面确认后重新抓包**：手动在编辑页把品牌选一次并保存，抓那次 edit 的 body，与纯接口拼的 body 做 diff，差异字段就是确认标记。
2. **CDP 页面内提交**：Playwright 打开编辑页，点完属性后在页面里 fetch `submit`。

### 原始抓包的结构（157 字段分组）

`POST mms.pinduoduo.com/glide/mms/goodsCommit/action/edit` —— 商品编辑保存。
带 `goods_id` 即编辑已有商品；新建走 `action/add` 拿到 `goods_id` 后，后续保存同样走 edit。

**实测样本**：157 个字段 / 6.3 KB JSON，`goods_id=1034730300956`，`cat_id=19301`（婴童尿裤）。

### 请求体分组（157 字段）

| 组 | 代表字段 | 说明 |
|----|----------|------|
| 标识与状态 | `goods_id` / `goods_commit_id` / `check_status` / `reject_reason` / `reject_status` | 定位哪条提交单 + 审核状态 |
| 基本信息 | `goods_name` / `tiny_name` / `cats` / `cat_id` / `cat_ids` / `goods_type` / `is_draft` | 类目是四级 ID（`[19298,19299,19301,0]`）+ 四级名称 |
| 素材 | `image_url` / `gallery` / `carousel_video` / `detail_video` / `tag_price_gallery` / `ingredient_gallery` / `nutrition_gallery` / `pack_label_image` / `medical_device_image` / `ai_carousel_gallery` / `ai_goods_video` | 主图、图集、视频、各类专项图 |
| 类目属性 | `goods_properties[]` / `propertys_tid` / `propertys_standard` / `spu` | 每条是 `{template_pid, template_module_id, ref_pid, pid, vid, content}` |
| 规格 SKU | `skus[]` / `size_spec_id` / `must_have_spu` | `skus` 每项含 `price` / `quantity_delta` / `spec` / `is_onsale` |
| 价格与限购 | `groups{}` / `market_price` / `two_pieces_discount` | `groups` 里装单买价、拼团价、限购数 |
| 物流 | `cost_template_id` / `shipment_limit_second` / `delivery_type` | 运费模板 ID、发货时效（秒） |
| 售后与服务 | `is_refundable` / `zhi_huan_bu_xiu` / `quan_guo_lian_bao` / `damage_claim` / `goods_srv_templates` | 七天无理由、只换不修、全国联保、破损包赔 |
| 校验签名 | `validate_message` / `validate_message_v2` / `crawlerInfo` / `service_time` | 见下 |

### 三个关键点

**① `crawlerInfo` 与请求头 `anti-content` 逐字节相同**

```
anti-content: 0asAfqnFGiQaF9mx_MpMbOMO1VDfB4yoWDKs__nCsBT6LeBV0tw_...
crawlerInfo : 0asAfqnFGiQaF9mx_MpMbOMO1VDfB4yoWDKs__nCsBT6LeBV0tw_...
```

同一个 512 字符的串，头里一份、body 里一份，服务端会比对一致性。field 名叫 crawlerInfo（客户端指纹信息），本质就是反爬签名。

**② `validate_message` / `validate_message_v2` 是服务端签发的发布闸门**

两个都是 64 位十六进制（SHA-256）。它们**不是客户端能算的**，是「校验/预览」那一步由服务端对当前商品内容算出来回传的，提交时必须原样带回。纯接口复现的卡点在这里：得先抓出校验接口。

**③ 抓到的这次提交是空壳草稿**

| 字段 | 值 |
|------|-----|
| `goods_name` / `image_url` / `goods_desc` / `weight` | 全空字符串 |
| `gallery` | `[]` |
| `skus[0].price` / `quantity_delta` | `0` |

只有类目（婴童尿裤 → 布尿裤/尿垫 → 布尿裤）和品牌属性（`pid=5` → `content="哇爱"`）有值。`check_status: 9` 对应「草稿/待完善」。实测查该商品素材位 `has_material=false`，与 `image_url: ""` 自洽。

### 复现还缺的接口

1. **校验/预览接口**：返回 `validate_message` / `validate_message_v2`（必需）
2. **类目属性接口**：拿 `goods_properties` 的属性模板（`template_pid` / `ref_pid` 从哪来）
3. **新建接口**：`action/add`（如果要从零建商品，而不是编辑现有）

抓到第 1 个，这个接口就能封装成 `pdd/publish/commit.py`。

## 代码调用

```python
from pdd import PddClient

client = PddClient()
client.load_session()                 # 默认读 pdd/.pdd_session.json
client.set_anti_content("...")        # 按需
data = client.api_post("/API_PATH", json_body={"a": 1})
```

## 协议要点（抓包对齐）

| 项 | 说明 |
|----|------|
| 站点 | `https://mms.pinduoduo.com` |
| 登录态 | Cookie `PASS_ID`（`SUB_PASS_ID` / `SUB_SYSTEM_ID` 用于多店铺子账号） |
| 反爬头 | `anti-content`（前端 JS 现算，缺失常见表现：系统繁忙 / 403 / 跳登录页） |
| 默认头 | `origin` / `referer` / `x-requested-with` / 与 Cookie 一致的 UA |
| 成功约定 | 商家后台多为 `success: true`；部分内部接口用 `error_code == 1000000`（本包两种都认） |
| 节流 | 默认两次请求间隔 300ms（`PDD_MIN_REQUEST_INTERVAL_MS`） |

## 环境变量

| 变量 | 含义 |
|------|------|
| `PDD_SESSION_FILE` | 自定义 Session 路径（单账号） |
| `PDD_SESSION_DIR` | 多账号仓库目录，默认 `pdd/.pdd_sessions` |
| `PDD_ACCOUNT` | 默认账号别名（不传 `--account` 时用它） |
| `PDD_COOKIE_PERSIST_MS` | Cookie 变化后落盘防抖，默认 `0`（立刻写） |
| `PDD_WATCH_INTERVAL_SEC` | `session watch` 轮询间隔秒，默认 `20` |
| `PDD_DOMAIN` | 默认 `mms.pinduoduo.com` |
| `PDD_API_BASE` | 默认 `https://mms.pinduoduo.com` |
| `PDD_CHROME_CDP` | CDP 地址（`session import-browser` / `watch` 的兜底值） |
| `PDD_MIN_REQUEST_INTERVAL_MS` | 请求最小间隔毫秒，默认 300，`0` 关闭 |

禁止把真实 Cookie / Session 提交进仓库；日志中 token 已脱敏，`accounts.json` 只存前后 4 位。

## 模块

| 文件 | 职责 |
|------|------|
| `client.py` | Session 读写 + `api_get` / `api_post` / `parse_response` + 节流 + anti-content 注入 + **Cookie 变化实时落盘** |
| `login.py` | 登录：会话探针 `probe_session` / `ensure_login` / `browser_login` / `login_with_cookie` |
| `anti_content.py` | `AntiContent` 三元组、`parse_devtools` 解析、本地生成器占位 |
| `galerie.py` | 图片三段式直传：`get_signature` → `get_upload_host` → `store_image` → URL |
| `material.py` | 商品素材信息只读查询：`get_goods_material` → `GoodsMaterial` |
| `goods.py` | 上架后校验：`fetch_goods_page` / `verify_published`（壳页判定 + 素材兜底） |
| `publish/commit.py` | `create_new` / `save` / `submit` + 本地结构校验 `_check_body` |
| `publish/_template.py` | 157 字段骨架 + 浅替换 |
| `publish/pipeline.py` | 编排：`publish_from_task_params` / `PublishOptions` / `dump_report` |
| `publish/feishu.py` | 飞书取数 / 回写 / 字段拍平 |
| `session/import_cookies.py` | Cookie 头 / CDP → Session payload（解析 + 白名单 + `PASS_ID` 强校验） |
| `session/store.py` | **多账号仓库** `AccountStore`：别名 → 文件、`accounts.json` 索引、原子写、跨进程锁、Cookie 合并 |
| `session/refresh.py` | **会话刷新器**（手动 CLI 与调度共用）：`refresh_shop` / `refresh_all` / `feishu_shops`；锁 → 探针 → 浏览器采集 → 验真 → 落盘 |
| `session/_shop_browser.py` | 身份探针与官方登录：登录态判据、店铺名比对、短信/滑块二次验证 |
| `session/_shop_directory.py` | 飞书「销售店铺 / 平台账户」查表：`resolve` / `credentials` / `list_shop_names` |
| `session/watcher.py` | **Cookie 守护** `CookieWatcher`：多账号并发从 CDP 同步，指纹不变不写 |
| `cli.py` | `python -m pdd`（session / api / gallery / material / publish / login / goods） |


## 待办（pdd 部分分工）

按优先级排列，每项完成后在本文件勾掉，并在 `tests/` 补对应单测：

1. [x] **登录闭环**：`pdd/login.py`（探针 + CDP 登录 + 账号密码/短信/人工三模式 + Cookie 落盘），
   `python -m pdd login` 一条命令。
2. [x] **编排层**：`pdd/publish/pipeline.py`——传图 → 建壳 → 保存 → 提交 → 校验 → 报告，
   中文键入参、重试、建壳幂等、报告落盘。
3. [x] **任务入口**：`apps/pdd_publish.py`（`JOB_NAME=pdd_publish` + `run(payload)` + `register`），
   入参照 `apps/jobs/pdd_publish.example.json`。
4. [x] **飞书取数 / 回写**：`pdd/publish/feishu.py`。
5. [x] **上架后校验**：`pdd/goods.py`（商品页 + 素材状态；实测壳页不可判在线，已改为素材优先）。
6. [ ] **类目属性接口**：`goods_properties` 的 `template_pid/ref_pid` 目前靠 `品牌属性pid`（默认 5）
   或直接透传抓包数组；换类目要能用接口拿到属性模板，才能彻底解掉「模板跨类目复用」这笔债。
7. [ ] **商品列表 / 改价 / 上下架**：`pdd/goods/`（分页、状态筛选）——需要抓包商品列表接口。
8. [ ] **多 SKU 规格模板**：`规格模板_list` / `规格参数N-名称/选择` → `skus[].spec`
   （`parent_id` / `spec_id` 由类目模板给，需要抓包补齐）。
9. [ ] **多桶常量**：详情图/素材中心其它桶的 `bucket_tag` 按抓包补到 `galerie.py`。
10. [ ] **风控预案**：登录/发布遇到人机校验时的处置（`common.jfbym` 已接图形验证码，
    滑块/二次校验待样本）。
11. [x] **`type` / `check_status` 取值表**：已从商品编辑页 JS 权威枚举（模块 `SgsJ`）拿到
    ——`MATERIAL_TYPE` 1..7、`MATERIAL_CHECK_STATUS` 1/2/3/101/102/103/201，见
    `pdd/material.py::MATERIAL_TYPE_NAMES`。
12. [x] **多账号 + Cookie 实时保存**：`pdd/session/store.py`（别名仓库 / 原子写 / 跨进程锁 /
    合并）、`pdd/session/watcher.py`（CDP 守护）、`PddClient(account=...)` 请求后自动回写、
    `session list|default|launch-chrome|sync-browser|watch`。
13. [x] **账号级并发调度**：`pdd.queue.run_multi_account_loop`——一进程多线程，每账号独立
    Cookie 罐与网关连接；`apps.pdd_publish` 支持 `payload.accounts`。
14. [x] **anti-content 采集**：`anti_content.capture_via_cdp`（借浏览器现算值 + 8 分钟缓存），
    商品列表/上下架/素材中心补上纯 HTTP 能力。
15. [x] **商品管理**：`pdd/goods_admin.py`（列表 / 草稿单 / can_edit / 上下架 / 批量 / 改价）。
16. [x] **短标题（1000132）**：定位到 `material/create {type:4, source:4}` 是正确写法。
    **2026-12-07 收口**：业务确认拼多多不上短标题，pipeline 不写 `type=4`、也不再有
    自动补写兜底（原来那条判据是 `"1000132" in str(exc)`，恒真 → 死代码，已删）；
    真报 1000132 走人工 + 联系类目运营。
17. [x] **submit 的「详情图」校验** —— 彻底解决：详情图是 `gallery` 里 `type=2` 的元素
    （主图 `type=1`，且第一张主图也要在 gallery 里）。建壳路径真机发布成功
    （goods=1037188596330）；克隆路径同样可用（goods=1037177572723）。
    另外 `cost_template_id` 必填、`goods_properties` 要给完整六件套。
18. [x] **图片空间登记**（`mall_file_id`）—— 不再需要：素材中心短标题写入失败
    （40002）不阻断发布，`tiny_name` 留空即可（真机验证 submit 依然 success）。
    要单独补白底图时再调 `batchCreateMaterial`。
19. [x] **多 SKU 规格**：`pdd/spec.py`——规格名列表（34 个/类目）、`spec/by/name` 幂等登记、
    自定义规格值、笛卡尔积组合；pipeline 传 `client` 时自动启用。
20. [x] **多桶常量**：`galerie.BUCKET_GOODS_IMAGE / BUCKET_MATERIAL / BUCKET_DETAIL / BUCKET_VIDEO`
    + `BUCKET_BY_PURPOSE`，并记录 pfs 与 img.pddpic.com 两个域名的区别。
21. [x] **类目属性模板** —— 用替代方案覆盖，不再单独实现：
    ① 克隆路径下属性随提交单继承（`copyGoodsCommit`），根本不需要查模板；
    ② 建壳路径仍支持 `goods_properties` 整包透传 / `品牌`+`品牌属性pid` 组装；
    ③ draco 系列接口已定位（`template/property/rule`、`rule/required`、
    `goods-property/entry/detail`（仅 GET，且是图书 ISBN 专用）、
    `template/property/value/search/spec/{templatePid}`），
    但编辑页的属性数据走 `leon` 加密隧道，取模板值仍需逆该隧道，性价比低于前两条。
22. [ ] **类目属性模板**：已定位 draco 系列接口
    （`/draco-ms/mms/template/property/rule`、`rule/required`、`goods-property/entry/detail`、
    `template/property/value/search/spec/`），其中 `entry/detail` **只认 GET**，
    `cat_id` 传了返回空对象，参数名待确认。当前仍用「`goods_properties` 透传 +
    `品牌`+`品牌属性pid`」，够发同品牌商品。
22. [x] **单测补齐**（本轮）：`tests/test_pdd_*` 共 7 个文件、**104 个用例**全绿
    （client / session_store / goods_admin / material / spec / pipeline / galerie）。
22. [ ] **价格三档的业务口径**：现在按平台硬规则自动兜底（单买价 = 拼单价 + 1 元、
    参考价 = 单买价 + 10 元）。业务表若给了明确单买价/参考价，应当以表为准。
23. [x] **单次发布编排 `pdd/publish/auto.py`（已于 2026-12-07 删除，由 `auto_run.py` 取代）**（2026-12-04）：判登录态 → 取队列任务 →
    读飞书记录 → 拼 `task_params` → 素材落本地 → 传图拿 URL → 拼 157 字段 →
    `save`/`submit` → 回写飞书 → ack；配套 `tests/test_pdd_publish_auto.py` 覆盖
    「过期不取单」「正常一单的 9 个事件顺序」。
    > 现状更正（2026-12-07）：`pdd/publish/auto.py` 与配套测试均已删除，入口统一为
    > `pdd/publish/auto_run.py`；本条保留为历史记录。
24. [x] **短信二次验证自动补码**（2026-12-04）：`pdd/session/_shop_browser.py::read_sms_code`
    +`_auto_sms`，接码源 `common.fnyunhao` / `common.sms`；未配置时连「获取验证码」都不点。
25. [ ] **接码源配置**：本机根 `.env` 的 `MYSQL_*` 与 `FNYUNHAO_TOKEN` 都还是空值，
    所以拼多多重登目前只能走到「手机号预填 + 等人工输码」。填上任一个源即可全自动。
26. [ ] **拼多多专用测试数据**：共享上架商品表是抖音口径（无 `类目ID`/`运费模板id`/
    `售价元`/`库存`/`重量克`），要跑通端到端发布需运营补齐这几列或单开一张拼多多表。

## 协作约定

- 只改 `pdd/` 下的文件；需要动 `common.*` 的能力，先在群里确认，避免和抖店/快手的改动冲突。
- 新增第三方库要同步 `requirements.txt` 与 `AGENTS.md` 的「库 → 用途」表。
- 业务接口一律「先抓包、再写代码、补单测」，单测用 `responses` mock，不打外网。
