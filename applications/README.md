# 独立应用与组合安装

[查看各应用的输入、输出和上下游交接](输入输出.md)

> 从应用 1.9.0 起，环境变量按应用隔离。旧共享配置示例仅适用于历史版本，请先阅读[独立应用配置与发布](../docs/独立应用配置与发布.md)。

开发新应用先读[恩零应用开发规范](../docs/恩零应用开发规范.md)，维护现有应用参照[存量应用规范对照表](../docs/存量应用规范对照表.md)。

当前支持 Python 3.11 及以上。命令从项目根目录执行。应用仍可在源码目录单独调试，安装端只需要 Worker 文件和选中的 ZIP。ZIP 不包含第三方依赖，安装时需要可用的 pip 源。仅安装自己构建或已核验来源的可信包。摘要用于识别相同文件，当前没有发布签名或系统权限隔离。

## 创建业务应用

在主仓库开发环境中执行以下命令。生成器使用核心 SDK 的锁定版本，不需要复制现有应用。

```powershell
python -m enling_adk create demo_orders
python -m pytest applications/demo_orders/tests -q
python -m taskhub_sdk run applications/demo_orders/jobs/example.json
python -m enling_adk build applications/demo_orders/app.json
python -m enling_adk export applications/demo_orders/app.json
```

新工程仅演示离线计算。业务处理写在 `src/workflow.py`，入口为 `main.py` 的 `run(payload)`。
新增源码和测试需分别登记到 `project_sources` 和 `development_files`。修改完成后执行
`python -m scripts.audit_app_dependencies --write`。生成器也会自动执行同样的检查。
完整套件的成员或版本变化时，工具会重新生成成员表并递增套件补丁版本。
生产套件仍按明确锁定的成员分发，升级时需同步更新相应版本。
若创建后全仓检查失败，已生成的工程仍保留，纠正报错后重新执行检查即可。
在管理端登记同名任务并将应用包安装到目标 Worker 后再派单。创建工程不会自动上线。

需要独占设备浏览器的应用，请在创建命令后加 `--browser`，或在应用清单顶层声明
`"capabilities": {"browser": true}`。这只声明调度资源，浏览器客户端仍需按需引入。
Worker 优先读取已激活版本的清单，在心跳中上报 `browser_jobs`，Server 按设备分配互斥位置。
旧版内置浏览器任务始终保留保护。新增浏览器任务上线前，请先更新 Server 和 Worker，
等待新版心跳生效再派单。运行中改变资源类型前先排空旧任务。源码新增任务后需重启常驻 Worker 重新发现。

## 应用试跑与就绪声明

在工程的 `app.json` 顶层按需增加以下字段。示例中的变量名只用于说明，实际凭据保留在设备环境中。

```json
{
  "env_packages": [],
  "trial": {"dry_run": true},
  "readiness": {
    "required": ["DEMO_ENDPOINT"],
    "alternatives": [
      {"required": ["DEMO_TOKEN"]},
      {"required": ["DEMO_USER", "DEMO_PASSWORD"]}
    ]
  }
}
```

**试跑**。业务入口确认支持试跑并验证副作用后才声明 `trial`。快捷命令
`python -m taskhub_sdk run demo_orders --record-id recExample --dry-run`
使用已激活版本的清单，未安装时使用源码。新应用固定执行一次，未声明时拒绝试跑。
试跑只允许 `dry_run: true`、`do_submit: false`、`submit_mode: "warehouse_draft"`，
同时传入关闭提交、飞书回写和数据库写入的开关。SDK 无法拦截业务代码自行发出的请求。
天猫试跑会保存真实仓库草稿。任务 JSON 和 `--payload` 仍禁止与试跑快捷参数混用。

**就绪检查**。Worker 按进程环境、根配置、`readiness.packages` 顺序只读检查非空变量。
这些目录仅用于探测，实际执行仍通过 `env_packages` 加载。检查不会验证令牌有效性或网络连通性。
`required` 中的变量全部必填。可选的 `alternatives` 按顺序选取第一组出现值的配置，
该组不完整时停止，不拼接下一组。每组可指定单独的 `package` 和额外触发该组的 `detect` 变量名。
心跳只上报任务名与版本，不上报字段名或值。修复文件配置后下轮心跳自动恢复，进程环境变更需重启 Worker。

**升级顺序**。先更新 Server 和 Worker 再分发新版应用。旧版安装包沿用原有三个上架任务的试跑参数和裂变检查。
仅更新应用包不会升级宿主 Worker 或宿主 CLI。没有就绪声明的普通应用沿用原来的领单方式。

## 给应用增加管理端表单

新工程生成空的 `form.json`。在自己的应用目录填写字段，旧工程还需将 `form.json` 加入
`app.json` 的 `development_files`。字段用于应用默认参数和创建任务两个页面，完整 JSON 仍可编辑。
例如以下声明让操作员输入记录编号、选择是否同步。

```json
{
  "fields": [
    {"key": "record_id", "label": "记录编号", "type": "text"},
    {"key": "sync_video", "label": "同步视频", "type": "boolean"}
  ]
}
```

- 仅支持顶层文本和布尔值。清空控件会移除该键，选择“否”会写入布尔值 false。未显示的字段随 JSON 保留。
- 可使用顶层 `hint` 提示操作者。表单只描述控件，不写凭据、不声明权限。字段的业务校验由应用负责。
- 运行 `python -m scripts.audit_app_dependencies --write` 生成 `taskhub_contracts/workflows/forms.json`，该文件随网关部署。不要手改生成物。单独安装 Worker 包不会更新网关目录。
- 网关重启后刷新应用列表。权限、渠道和准备节点仍来自网关及工作流配置。无表单的应用继续使用 JSON。

## 目录导航

- `applications/<任务名>/` 是唯一业务入口，含清单、可编辑源码、配置样例、依赖锁和离线测试。每个任务都可独立导出，无需复制其他应用。
- [sdks/](../sdks/README.md) 定义内部发行包、文件归属、精确版本和依赖。
- `deploy/bundles/` 只声明安装的应用和版本。[工作流说明](../deploy/bundles/README.md) 包含各任务的分组和设备分工。
- `taskhub_contracts/` 保存调度规则与旧回执兼容逻辑。Server 不加载应用实现，Worker 根据安装指针在子进程执行应用，也支持源码兼容模式。平台库继续提供登录、会话和业务接口，开发者通过随包 wheel 使用这些能力。
- 飞书应用各自使用工程根目录的 `.env.example`，见[应用依赖清单](DEPENDENCIES.md)。

## 改业务时从哪里开始

| 需求 | 修改位置 |
| --- | --- |
| 抖店发货时效、规格图校验 | [policies.py](doudian_publish/src/policies.py) |
| 抖店单品上架 | [workflow.py](doudian_publish/src/workflow.py)，任务参数入口在 [publish.py](doudian_publish/src/publish.py) |
| 拼多多上架、每日计划和采集单元 | [上架](pdd_publish/src/workflow.py)、[计划](pdd_daily_plan/src/workflow.py)、[单元](pdd_daily_unit/src/workflow.py)、[每日飞书同步](pdd_daily_feishu_sync/src/workflow.py) 各自维护流程 |
| 天猫素材、运费和提交检查 | [天猫上架 src](tmall_publish/src/) 下按职责拆分，workflow.py 负责串联 |
| 快手分页和飞书同步 | [采集](kwaixiaodian_video_collect/src/workflow.py)、[分页](kwaixiaodian_video_page/src/workflow.py)、[视频写入](feishu_kwai_video_sync/src/rules.py)、[投放检查](feishu_kwai_delivery_check/src/rules.py) |
| 多应用共享的商品或同步规则 | [domains](../domains/README.md) 中维护，升级对应 SDK 后由各应用选择版本 |

### 1.7.0 的设备目录迁移

各应用只从工程根目录的 .env 加载配置。设备安装和版本绑定见[配置说明](../docs/独立应用配置与发布.md)。

### 1.6.0 的 Python 调用迁移

旧 CLI 和任务 JSON 保持原用法。外部 Python 脚本按下表更新导入，公开的业务方法保留原签名。其他应用通过任务契约交换数据，不能直接导入下表中其他应用的源码。

| 原模块 | 当前模块 | 用途 |
| --- | --- | --- |
| doudian.publish.pipeline | [applications.doudian_publish.src.pipeline](doudian_publish/src/pipeline.py) | publish_product |
| doudian.publish.auto | [domains.doudian_publishing.auto](../domains/doudian_publishing/auto.py) | 查审核、核对回执、回写 |
| doudian.publish.pipeline | [domains.doudian_publishing.identity](../domains/doudian_publishing/identity.py) | build_product_link、attach_product_identity |
| pdd.publish.pipeline | [applications.pdd_publish.src.pipeline](pdd_publish/src/pipeline.py) | PublishOptions、publish_from_task_params |
| tmall.publish.feishu_map、feishu_writeback | [applications.tmall_publish.src](tmall_publish/src/) 下对应模块 | map_prepare_to_publish、write_publish_result |
| kwaixiaodian.collect.repository、snapshots | [domains.kwai_video](../domains/kwai_video/) 下对应模块 | 视频写入与读取 |
| pdd.crawler.profit_crawler.job | [domains.pdd_profit.job](../domains/pdd_profit/job.py) | 普通采集和每日单元共用的流程 |

[平台 SDK](../platforms/README.md) 的源码位置已调整，客户端仍以平台名导入。上架和审核共用回执，审核包不包含上架应用的提交流程。

### 1.5.0 的 Python 调用迁移

任务名、任务 JSON 和 Worker 调用方式保持兼容。直接导入内部模块的脚本要更新路径。

- 抖店的 publish_from_task_params、publish_one_record 从 applications.doudian_publish.src.workflow 导入。旧的 doudian 顶层和 doudian.publish.auto 已移除这两个导出。
- 拼多多的 AutoRunOptions 和 auto_run 从 applications.pdd_publish.src.workflow 导入。单独调试使用 python -m taskhub_sdk run publish.local.json。每日计划和单元也分别由各自应用提供。
- 商品资料由 taskhub_product 迁至 domains.product，原 common.product_config 的配置能力迁至 domains.product.settings。快手飞书同步由 kwaixiaodian.feishu 迁至 domains.kwai_sync，各任务的回调保留在应用内。

## 解耦边界

[按应用查看 SDK、平台包、公共模块和版本](DEPENDENCIES.md)。运行 `python -m scripts.audit_app_dependencies` 会为每个工程构建临时包并检查导入边界，不读取业务配置。清单或锁定版本改变后用 `--write` 重新生成依赖表。

| 关系 | 已经分离的部分 | 仍然存在的依赖 |
| --- | --- | --- |
| 应用之间 | 单包只携带一个应用入口，不引用其他应用源码。独立虚拟环境可分别安装和切换版本 | 数据契约仍要兼容。例如商品准备输出 task_param，分页沿用采集批次，审核依赖原商品回执 |
| 应用与网关 | 应用不导入 taskhub_server，可在本机离线运行测试 | 领单、续租、撤销、审核重排、裂变派发和部分动态配置仍通过网关 API 完成 |
| 应用与 Worker | 应用不导入 scheduler，可通过 SDK 独立调试 | 常驻 Worker 需要 SDK、公共库与协议定义。默认允许兼容源码，生产只用安装包时设置 TASKHUB_INSTALLED_ONLY=1 |
| 网关与 Worker | 分开部署，独立安装依赖，不互相导入实现 | 共享 taskhub_contracts。新增普通任务不需要把业务源码部署到两端，新的调度语义仍要配套升级 |
| 平台与资源 | 拼多多采集和发布分别从 pdd.session 获取账号和会话。快手飞书只读取快照，不携带采集浏览器 | 上架及需要登录的采集在同机互斥。审核回原设备，配置、会话和防重记录跨版本保留 |
| 包与工程 | 开发 ZIP 含本地运行库 wheel，Worker ZIP 直接带公共源码，独立工程可重建 | 主仓库首次构建仍从共享源目录取文件。精简套件在传输时去重，各应用安装后保留独立副本。升级 SDK 需重发选择升级的应用 |

### 内部 SDK 分工

- `taskhub_sdk` 管理任务 JSON、注册、安装、版本指针、子进程及日志。所有应用默认带 `taskhub_gateway` 网关客户端、`taskhub_core.envload`、`taskhub_core.defaults` 和 `taskhub_core.runlog`。携带客户端不表示每个任务都需要在线网关。
- `taskhub_contracts` 描述调度、上架和采集关系。准备包仅带任务标识定义。兼容层仍识别抖店审核、拼多多核验、飞书裂变，Server 仍维护特定工作流的派发逻辑。网关按任务名过滤，未要求每个节点严格匹配指定版本。
- `domains.product` 只消费当前应用环境中的商品表和素材字段。
- `taskhub_collection`、`taskhub_db`、`taskhub_feishu`、`taskhub_browser` 等按清单随包交付。各平台库提供具体协议和会话实现。抖店上架和审核共用运行库，审核虽然只走 HTTP，包里仍含浏览器组件。
- 外部依赖按功能保留，包括 MySQL、飞书、浏览器、设备会话和拼多多的既有外部运行环境。服务端生产环境还需 Redis。虚拟环境隔离 Python 依赖，不隔离设备文件、账号权限和环境变量。

### 命令和配置迁移

从仓库根执行 `python -m taskhub_sdk list` 查看可用任务。版本为 null 表示使用源码，加 --installed 只显示安装版本。运行 python -m taskhub_sdk run 任务文件.json，或直接把 JSON 路径作为唯一参数。Python 调用方从 taskhub_sdk.local 导入 run_job、get_job 或 list_jobs，从 taskhub_sdk.jobfile 导入 load_job_file。命令行只输出状态，需要完整回执时使用 run_job。命令正常完成返回 0，执行异常返回 1，参数无效或业务返回失败时返回 2。

以下示例只用本机测试数据。指定注册名时允许传入 --payload JSON，不能与 --dry-run 或其他快捷参数混用。试跑天猫可能保存真实草稿。任务文件内的提交开关必须直接在文件中设置。

```powershell
python -m taskhub_sdk list --installed
python -m taskhub_sdk run applications/doudian_publish/jobs/offline.json
python -m taskhub_sdk run pdd_crawler --payload '{}'
```

升级前请逐个应用迁移客户配置，保留原件以便回滚。

## 自动上架

[抖店工作流与分机安装](../deploy/bundles/doudian_auto_publish/README.md) 说明如何复用查询、商品准备和平台专用节点。单独上架仍可直接提交完整商品参数。

## 标准模板

新工程先读[恩零应用开发规范](../docs/恩零应用开发规范.md)，使用 `python -m enling_adk create demo_orders` 生成离线模板。交付时记录客户差异、写入防重和恢复步骤。仅在跨设备或需独立重试时拆分上下游。

[抖店上架独立工程](doudian_publish/README.md) 展示了如何分开应用源码、公共依赖、调试样例和设备状态。主仓库中运行以下命令。

```powershell
python -m enling_adk export applications/doudian_publish/app.json
python -m enling_adk build applications/doudian_publish/app.json
python -m taskhub_sdk applications/doudian_publish/jobs/offline.json
```

开发者拿到 `dist/doudian_publish-1.7.14-dev.zip`，解压后通过 requirements.txt 安装其中的公共 wheel 与可编辑工程。Worker 只安装 `dist/doudian_publish-1.7.14.zip`。两种构建都排除真实配置、会话和日志。开发包依赖声明在 pyproject.toml，第三方版本由 requirements.lock 与清单共同校验。

新增同类应用时按以下顺序处理。

1. 在独立目录放置 main.py、src、jobs、tests 和 app.json。入口接收 payload 并返回可序列化的字典。
2. `project_sources` 列出相对于应用目录的部署源码。`sdk_lock` 必须列出全部直接和间接 SDK 版本，文件归属由 sdks 下各清单声明。
3. `development_files` 只列可公开的离线样例、测试及配置示例。`pyproject.toml` 的 dependencies 与 sdk_lock 一致。业务变更升级应用版本，公共代码变更同时升级运行库版本。
4. 用独立目录执行安装、离线测试和重打包，再在最小 Worker 上验证心跳、领取、日志、回执和异常处理。任务之间通过 Server 传递业务数据。跨版本会话和回执统一通过 `taskhub_core.envload.repo_root()` 定位。

## 从开发包调试

在开发 ZIP 内的同名工程目录执行以下命令。调试器选择该虚拟环境，模块名填写 taskhub_sdk，参数填写 debug task.local.json。该命令会执行业务，调试上架请先检查平台提交方式。仅验证安装时只跑 unittest。

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m unittest discover -s tests
.venv\Scripts\python -m taskhub_sdk debug task.local.json
.venv\Scripts\python -m enling_adk build app.json
```

运行库改动时同时升级相应 SDK 清单、sdk_lock 与 pyproject.toml 中的 wheel 版本，防止 pip 继续使用旧实现。SQL 与映射 JSON 逐项列入 resources。应用内容变化时升级应用版本与关联套件版本。开发包不含 node_modules、浏览器、生产凭据或数据库。

第三方库按应用选择。requests 请求业务接口，python-dotenv 加载配置，PyMySQL 和 cryptography 支持数据库连接与认证，Playwright 操作浏览器，Pillow、NumPy 和 OpenCV 处理图像，openpyxl 与 et_xmlfile 解析表格。标准库 unittest 用于离线测试，venv 和 subprocess 用于隔离，zipfile 与 tomllib 用于分发及版本校验。

## 最小部署

- Server 需要 `taskhub_server/`、`taskhub_contracts/`、`common/`。安装 `python -m pip install -r taskhub_server/requirements.txt`，运行 `python -m taskhub_server`。
- Worker 需要 `scheduler/`、`taskhub_sdk/`、`taskhub_contracts/`、`common/`。安装 `python -m pip install -r scheduler/requirements.txt`。完整执行器使用 `scheduler/.env`，配置 `DEVICE_ID`、`TASKHUB_BASE_URL`、`TASKHUB_TOKEN`。用 `python -m scheduler` 启动。
- 先升级网关，再启用独立 Worker。旧网关不识别设备安装清单。新网关兼容没有清单字段的旧设备，收到空清单时不派发任务。Worker 首次上报成功后才领单。设备版本信息在 RPA 心跳的 `app_versions`，可领取的任务名在 `installed_jobs`。
- 完整仓库默认兼容旧源码任务，同名应用优先执行独立包。只使用新包时，在 `scheduler/.env` 设置 `TASKHUB_INSTALLED_ONLY=1`。源码任务按 app.json 发现，仍依赖根 `requirements.txt`。没有 `applications/` 的设备可空载启动。
- `TASKHUB_APP_HOME` 默认是用户目录下的 `.taskhub/apps`。若自定义，请在安装和运行进程的系统环境中指定同一绝对路径，并使用相同的系统用户。安装 CLI 不自动加载根 `.env`。

## 构建与安装

开发机分别构建一个独立包和一个套件。

```powershell
python -m enling_adk build applications/bianjie_goods_overview/app.json
python -m taskhub_sdk bundle deploy/bundles/feishu_links.json
```

将所需 ZIP 复制到目标设备后安装。下例假定文件放在设备的 dist 目录。

```powershell
python -m taskhub_sdk install dist/bianjie_goods_overview-1.7.11.zip
python -m taskhub_sdk install dist/feishu_links-1.7.10.zip
python -m taskhub_sdk list
```

套件包含 `feishu_query_records`、`feishu_link_split`、`feishu_prepare_product`。也能分别使用对应目录的 app.json 构建单包。套件不会创建或触发任务。保留网关已有的单下游、动态拆分、汇总、分页和准备节点逻辑，设备可以只安装组合中的一个节点。检查店铺、账号和设备绑定，确保每个节点都有能领单的设备。现有工作流不会自动将固定设备改派到其他设备。

安装时独立创建虚拟环境并导入入口。自检不验证数据库、线上权限、登录态或业务配置。所有成员自检成功后逐个切换版本，切换阶段没有跨应用事务。重复安装相同包会复用版本。代码或依赖变化时递增 app.json 中的版本并同步更新套件。保留旧目录即可切回已安装的版本。

```powershell
python -m taskhub_sdk activate feishu_query_records 1.0.1
```

版本在启动子进程时确定，已启动任务继续使用原目录。网关目前按任务名过滤，未锁定工作流的运行版本。任务提交结果未知时先核查回执，不要盲目重跑。

## 配置与调试

业务凭据仅写入各应用自己的 .env，安装包不包含真实配置。

本地测试使用 `python -m taskhub_sdk run path/to/job.json`，文件包含 `job` 和 `payload` 对象。该命令实际执行业务，控制台只汇报成功状态。与 Worker 一样优先使用已安装版本。未安装时默认从源码运行。本地开发想单独试源码，可给当前终端设置一个空的 `TASKHUB_APP_HOME`，并关闭 `TASKHUB_INSTALLED_ONLY`。离线回归用 `python -m pytest tests/test_modular_apps.py -q`。

## 开发约定

将任务入口保存在 `applications/<任务名>/main.py`，将本应用的流程与规则放到同级 src 目录，在同目录的 `app.json` 声明唯一任务名、三段版本号、协议版本 1、入口 `applications.<任务名>.main:run`、源码白名单、依赖和自检模块。入口接收一个字典并返回含布尔型 ok、可编码为 JSON 的字典。新入口可直接提供 run 函数，独立包无需改注册表。当前构建器只收录 Python 源码，有额外 SQL、模板或浏览器资源的应用需先补资源打包支持。

公共商品逻辑位于 `domains/product/`，原抖店目录仅保留渠道专用逻辑。调度端通过 `taskhub_contracts/` 获取声明。不要从 Worker 或 Server 导入应用实现。

标准库 argparse 解析命令，pathlib 和 shutil 管理目录，zipfile 构建安装包，hashlib 校验内容摘要，venv 建立虚拟环境，subprocess 运行解释器，tempfile 隔离回执，importlib 按需加载入口，json 传递任务。python-dotenv 读取配置，requests 访问 HTTP，Pillow 支持设备预览，PyMySQL 与 cryptography 支持数据库连接，openpyxl 解析报表。Server 使用 FastAPI、Uvicorn、PyJWT 和 Redis。
