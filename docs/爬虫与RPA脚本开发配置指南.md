# 爬虫与 RPA 脚本开发配置指南

先在本机用 JSON 跑通一个浏览器任务，再把同一份参数交给测试 Worker 验证调度。生产由 Docker Compose 运行恩零 Server 和 Web，独立 Windows Worker 执行业务。 [公共模块使用手册](公共模块使用手册.md) · [Docker 生产部署](TaskHub环境安装与部署.md#server)

## 1. 先把业务步骤走一遍

以「输入商品标题，点击预览，读取预览结果」为例。先在测试店铺或本机样例页手工执行一遍。记下进入页面的条件、输入来自哪个字段、页面成功后出现什么，以及失败时可见的提示。把一次操作分成**找到页面、填值、触发、验证结果**四步，调试时才能判断到底停在哪一步。

- **接口读取**适合商品查询、类目、属性模板、飞书记录和状态回查。优先使用已有业务客户端，明确输入、HTTP 超时、分页条件和成功字段。HTTP 200 表示服务返回了响应，业务是否成功还要看响应体及预期结果。
- **浏览器操作**适合登录、选店、填写依赖键盘事件的控件、在网页上观察报错及提交结果。先看平台已有 `browser/`、`session/` 和 `publish/`，再复用 `taskhub_browser` 的启动、会话、定位和监听。
- **组合流程**常见于上架。浏览器建立会话并核对店铺，业务客户端请求类目和规则、传图和提交，最后回查平台结果。一个账号的 Cookie、店铺、目标设备须对应，避免复用到其他店铺。

只在有权限的账号和页面上开发。先采集接口路径、必要字段、响应结果及异常样例。测试材料去掉 Cookie、授权头、手机号、短信和商家敏感信息。页面需要人工确认时，在任务报告里清楚写出需处理的步骤和现场状态。

### 列表采集单独验证分页

假如要采集商家后台的商品列表，先只读一页，核对店铺、状态筛选和每条记录的商品 ID。继续读取时保存接口返回的下一页游标，看到结束标记就退出，并设单次最大页数。用平台商品 ID 去重，以已完成页或已确认的记录作为断点。游标失效时按接口支持的筛选区间重新查，小范围重叠可以用商品 ID 消掉重复。

给每次网络请求配置超时，用有上限的次数重试可恢复的超时和服务端错误。遇到服务器返回限流或明确等待时间，按其要求放慢。遇到账号失效或业务参数错误，记录原因并结束本次操作。发送草稿或上架等会写外部状态的请求超时后，应先查回结果，再决定是否重新提交。

## 2. 把脚本放到正确的层

1. **平台接口**放在 `platforms/`，例如抖店登录在 `platforms/doudian/browser/`。多应用共享的业务步骤放在 `domains/`。
2. **任务入口**放在 `applications/<应用名>/main.py`，由 `app.json` 的 `entrypoint` 指向它。SDK 自动发现清单，无需在注册表中手动添加导入。
3. **公共模块**先查再复用，例如 `taskhub_feishu`、`taskhub_browser.rpa`、`taskhub_sms`、`taskhub_core.runlog`。项目约定修改共享 API 前需先确认签名和调用方影响。单个平台的业务判断就近放在该平台或任务入口。
4. **网关**登记应用、安排 Worker、保存状态、续租和执行日志。平台提交结果由 Worker 业务代码判断。创建下游时，网关按配置把上游结果交给下游。请同时检查注册表名称、后台应用名和任务 JSON 的 `job`。

任务成功返回 `{"ok": true, ...}`，预计的业务失败返回 `{"ok": false, "error": "可读原因"}`。非预计异常可交给统一入口记录调用栈。返回值应可 JSON 序列化，留必要的 ID 和摘要。飞书准备任务产出 `task_param`，通过上下游配置映射到发布任务，准备节点只查询，发布任务才在实际执行设备下载和处理素材。

新任务的本地 JSON 建议显式写 `env_packages`，例如 `["pdd"]` 代表加载拼多多配置。在管理端登记应用时也检查对应的环境包配置。任务提交开关和 `cdp_url` 是运行参数，放在 `payload` 顶层；商品资料放在 `task_param` 或该入口接受的兼容键中。

[应用注册表](../taskhub_sdk/registry.py) · [任务 JSON 格式](../applications/TASKS.md) · [上下游协议](任务节点与上下游协议.md)

## 3. 用本机样例页练习一次

### 准备一个即开即用的测试页面

在独立测试目录保存以下内容为 `index.html`。把该目录传给 Python 的 HTTP 服务，监听回环地址。示例只在页面内更新一个预览，没有调用商家后台接口。

```html
<!doctype html>
<meta charset="utf-8">
<title>RPA 本机练习</title>
<label for="title">商品标题</label>
<input id="title">
<button type="button" id="preview">生成预览</button>
<output id="result" data-testid="preview-result"></output>
<script>
  document.querySelector('#preview').addEventListener('click', () => {
    document.querySelector('#result').textContent = document.querySelector('#title').value
  })
</script>
```

```powershell
python -m http.server 8765 --bind 127.0.0.1 --directory "D:/RpaFixture"
```

用项目自动化 Chrome 打开 [本机练习页](http://127.0.0.1:8765/index.html)。尚未启用自动化浏览器时，在仓库根目录可执行下面的命令。它会尝试复用项目 CDP，没有可用实例时再按自动化 profile 启动。

```powershell
python -c "from taskhub_core.envload import load_envs; from taskhub_browser import ensure_automation_chrome_cdp; load_envs(); ensure_automation_chrome_cdp()"
```

### 编写任务入口

在仓库根目录执行 `python -m scripts.create_app rpa_preview_demo --browser`。将下面的示例放入 `applications/rpa_preview_demo/src/workflow.py`，替换模板的 `process` 实现。示例已经返回含 `ok` 的完整回执，模板入口已直接返回 `process(payload)`，保留业务失败状态。同步修改生成的示例任务和测试，覆盖标题为空和预览成功两种情况。

`--browser` 只声明浏览器占用。源码练习需要安装 Playwright。打包前把 [浏览器 SDK](../sdks/browser/sdk.json) 和它依赖的核心、网关 SDK 加入已有的 `sdk_lock` 和 `pyproject.toml`，将第三方依赖同步至 `app.json` 的 `dependencies` 和 `requirements.lock`。按[开发与打包说明](../applications/README.md)核对依赖后运行 `python -m scripts.audit_app_dependencies`。

```python
"""在本机练习页验证输入、点击和可见结果。"""

# Playwright 附着已有的自动化浏览器，业务完成后释放本次调试连接。
from playwright.sync_api import sync_playwright

from taskhub_browser.listen import select_page
from taskhub_browser.rpa import rpa_action, rpa_type
from taskhub_core.defaults import resolve_cdp_url
from taskhub_core.runlog import get_logger
from taskhub_gateway.lease import ensure_lease

JOB_NAME = "rpa_preview_demo"
FIXTURE_URL = "http://127.0.0.1:8765/index.html"
logger = get_logger(JOB_NAME)


def process(payload: dict) -> dict:
    title = str(payload.get("title") or "").strip()
    if not title:
        return {"ok": False, "error": "缺少 title"}

    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(
            resolve_cdp_url(payload.get("cdp_url")), timeout=5000,
        )
        try:
            page = select_page(browser, url_contains=FIXTURE_URL)
            if page.url != FIXTURE_URL:
                return {"ok": False, "error": "请打开指定的本机练习页"}

            ensure_lease()
            logger.info("步骤:填写本机练习页标题")
            rpa_type(page.get_by_label("商品标题"), title, timeout=5000)

            ensure_lease()
            rpa_action(page.get_by_role("button", name="生成预览").click, timeout=5000)
            preview = page.get_by_test_id("preview-result").inner_text(timeout=5000)
            if preview != title:
                return {"ok": False, "error": "标题预览校验失败"}
            logger.info("步骤:标题预览校验通过")
            return {"ok": True, "preview": preview}
        finally:
            # CDP 附着的 close 释放本次连接，保留宿主 Chrome。
            browser.close()
```

在 `applications/rpa_preview_demo/jobs/` 下创建 `rpa_preview_demo.local.json`，写入以下内容。浏览器已经打开练习页后，在仓库根目录执行 `python -m taskhub_sdk list` 确认能看到应用，再用 `python -m taskhub_sdk applications/rpa_preview_demo/jobs/rpa_preview_demo.local.json` 验证。成功时会返回 `preview`，运行日志见 `logs/rpa_preview_demo/`。

```json
{
  "job": "rpa_preview_demo",
  "payload": { "title": "用于练习的商品标题" }
}
```

如果页面是动态加载的，等待目标元素出现或等待成功标志。公共操作自带 2–4 秒停顿，该停顿适合界面动作之间留间隔，最终仍以页面状态、响应或平台回查验证结果。定位器优先选择角色、标签和稳定的测试 ID，避免依赖页面列表偶然的第几个位置。

## 4. 配置设备、浏览器和账号

### 本机与 Worker 配置

Windows Worker 仓库根 `.env` 存 `TASKHUB_BASE_URL`、`TASKHUB_TOKEN`、`DEVICE_ID` 和公共飞书、MySQL、接码等配置，平台目录 `.env` 存业务专用键。用对应的 `.env.example` 作模板。生产 Worker 设置 `TASKHUB_BASE_URL=https://taskhub.waai.space`，同机联调设置 `TASKHUB_BASE_URL=http://127.0.0.1:8088`。地址填到域名或端口即可，客户端会拼接接口路径。`TASKHUB_TOKEN` 填对应网关的口令，`MYSQL_HOST` 填 Worker 能访问的业务 MySQL 内网地址。

从生产 Worker 执行 `curl.exe -fsS https://taskhub.waai.space/health`，可检查公网 Nginx、内网穿透和 Docker Web 到 Server 的 HTTP 链路。再从管理后台确认设备心跳。`GET /dispatch/next` 可能领取实际任务，领单与续租应在隔离任务上验收。

本机原生开发 Server 默认读取根 `.env` 的 `MYSQL_*`，可用 `REDIS_URL` 复用旧队列的 Redis。测试或隔离联调可显式指定 SQLite 文件。生产的 Server 和 Web 通过独立的 Compose 环境文件配置。任务、租约和运行批次写入专用 MySQL 调度库，每个调度库运行一个活动 Server。Redis Pub/Sub 转发任务事件并唤醒领单，断线时 Server 继续通过数据库领单并重试 Redis 连接。Worker 仍通过 HTTP 接口领取和回报，生产业务接码和商品结果继续使用独立的 MySQL 业务库。

同一台电脑的实例使用登记一致的 `DEVICE_ID`。在恩零的设备和账号管理页配置匹配的设备、平台、子账号和允许登录设备。任务指定的设备只有符合这些约束才会领单。对需要 Chrome 界面的任务，Worker 应运行在目标账户的交互式 Windows 会话，Chrome 与 profile 对该账户可访问。

### 浏览器会话和配置优先级

- 指定 `payload.cdp_url` 时优先使用；通用解析器再读 `CHROME_CDP` 和已有业务兼容键，默认回环地址 `http://127.0.0.1:9222`。
- 运行期复用项目的 `.chrome_automation_profile`，可按现有约定用 `CHROME_USER_DATA_DIR` 覆盖。普通日常 Chrome 只用于一次性导入会话，正式运行使用自动化窗口。拼多多当前保留多账号 profile。
- 优先附着已运行的浏览器并核对页面和店铺。不要让多个进程同时抢同一个 profile。任务结束清理本次创建的临时文件、监听器或 Playwright 连接，宿主浏览器生命周期按平台已有机制管理。
- 先跑会话探活再决定是否登录。新设备没有 Session 时依赖正确的登录账号配置。手机号登录需要分清**商家登录手机号**和**接码服务自己的账号**。Sms 已发送但查不到时，检查目标号码、触发时间与来源渠道。
- 回环调试端口连接失败时，先验证运行 Worker 的机器上 `/json/version` 是否响应。已打开 Chrome 窗口仍可能没有启用 CDP。跨机器调试需附着实际启用 CDP 的浏览器，SSH 转发只连接已存在的端点。

[配置示例](../.env.example) · [浏览器公共模块](../sdks/browser/src/taskhub_browser/README.md) · [Server 与 Worker 部署](TaskHub环境安装与部署.md#server)

## 5. 从试跑到上线

1. **单元验证。** 用模拟响应测试参数映射、错误处理、分页停止条件和素材排序。对操作状态多的页面，加样例覆盖迟到元素、登录失效和错误页。确保日志能区分「没触发请求」「请求失败」和「结果字段不全」。
2. **本机单条。** 用独立测试店铺、素材和记录。先测试登录、读表、路径和配置，再验证图片与规格。任务 JSON 选择平台自己的提交开关。
3. **单 Worker 调度。** 在隔离的任务队列登记应用和测试设备，新建「立即执行」任务。可用 `python -m scheduler --max-tasks 1 --once-empty-exit` 领取一条。看任务 ID、运行批次、实际设备和上游结果。上述练习页任务也可由 Worker 运行，页面和 CDP 必须在该设备。
4. **多设备验证。** 分别绑设备 A、B 创建两条任务。检查是否各领各的、是否并行启动、设备解绑时是否按预期停止领取。断网、取消和超时时，要验证同一次执行不会误覆盖后续批次的结果。执行中取消由 Worker 感知并终止子进程，已发出的外部提交可能已经被平台受理。
5. **真实提交前核对。** 核对目标店铺、类目、预览、素材和 SKU。收到超时或缺商品 ID 时，先查平台记录或草稿，再决定重试。外部提交、回写飞书、写库属于不同动作，日志分开写，可辨别需要补写还是重新提交。

### 三个平台的试跑区别

- **抖店**用提供商品参数的入口，在 `payload` 顶层同时设 `"do_submit": false` 和 `"update_feishu": false`。这会跳过最终提交和飞书回写，仍可能登录、下载与上传。仅凭记录 ID 的兼容入口仍有回写行为，飞书准备自动创建的抖店下游会移除 `do_submit`，恢复正式提交默认值。
- **天猫**核对登录、会话导出和类目页时设 `"skeleton_only": true`。测试仓库草稿时设 `"submit_mode": "warehouse_draft"` 和 `"update_feishu": false`。仓库草稿会真实写入平台。示例和缺省模式均为 `formal`。
- **拼多多**用商品参数路径，在任务 `payload` 顶层设置 `"mode": "once"`、`"dry_run": true`、`"do_submit": false` 和 `"update_feishu": false` 查看请求体，仍可能联网查类目和登记规格值。单独使用 `"do_submit": false`  可能保存草稿。

### 排查时先看哪一步

- **没有领取。** 查任务是不是在调度队列、是否到了计划时间、维护是否暂停领取、设备与账号限制、上一次是否还有未结束的运行批次。
- **浏览器连接失败。** 查报错 Worker 的 Chrome 路径、CDP 端口和 profile 是否已被使用。用人工桌面确认实际浏览器页，再看任务是否选对页面。
- **页面已登录但接口失败。** 核对 Cookie 是否属于这家店，登录后页面和接口探活是否都通过。网页显示已进入工作台只说明页面到了那一步。
- **取数正确、商品结果不对。** 沿着飞书准备结果、平台字段映射、预览、提交回报依次检查。电脑、手机图片和详情切片分开校验，规格图要检查实际绑定的规格名或值。
- **日志没写清原因。** 增加阶段日志和错误范围，例如「详情图尺寸校验失败」或「平台返回商品 ID，飞书回写失败」。记录任务标识、耗时或数量即可，禁止打印密码、验证码、Cookie、完整令牌和整包业务参数。
