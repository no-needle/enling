# 拼多多接口上架目录与流程

本文按 2026-12-07 工作区源码整理。生产入口按当前单店通过设备调度器派发 `once` 的口径绘制。文件清单包含源码、配置示例、映射数据和说明文档。实际 Session、凭据、缓存和运行产物不在清单内。

生产环境在 Docker Compose 内运行 恩零 服务和管理前端，Windows Worker 在本机运行调度器、浏览器和平台应用。安装与接入见 [恩零 Docker 部署手册](../../../docs/恩零环境安装与部署.md#server)。

## 生产入口

| 路径 | 领取入口 | 任务内容 | 完成回报 |
| --- | --- | --- | --- |
| **生产 `once`** | `scheduler` 以 `DEVICE_ID` 请求 `GET /dispatch/next` | `job + payload`，由 `taskhub_sdk.local.run_job` 执行 | `ack_dispatch_task` 回报设备调度任务 |
| 手工 CLI | `python -m pdd` 或 `python -m taskhub_sdk run publish.local.json` | 由子命令、任务文件或飞书定位参数提供 | CLI 输出和可配置的本地报告 |

生产阅读顺序为 [scheduler/worker.py](../../../scheduler/worker.py) → [applications/pdd_publish/main.py](../../../applications/pdd_publish/main.py) → [applications/pdd_publish/src/workflow.py](../../../applications/pdd_publish/src/workflow.py) → [pipeline.py](../../../applications/pdd_publish/src/pipeline.py) → [commit.py](../../../platforms/pdd/publish/commit.py)。

```mermaid
flowchart TD
    A["恩零 设备调度队列"] --> B["scheduler 按 DEVICE_ID 领取"]
    B --> C["taskhub_sdk.local.run_job 执行 pdd_publish"]
    C --> D["applications/pdd_publish/main.py 解析 once 参数"]
    D --> E{"已提供商品参数？"}
    E -->|是| G["auto_run 归一化字段"]
    E -->|否| F["feishu 按记录 ID 或公式取数"]
    F --> G
    G --> H["准备 Session、分流素材、解析类目"]
    H --> I["pipeline 保存、按开关提交及校验"]
    I --> J["应用按条件回写飞书并返回报告"]
    J --> K["scheduler 确认设备调度任务"]
```


## 商品保存与提交

```mermaid
flowchart TD
    A["auto_run 已准备字段、素材与类目"] --> P{"dry_run？"}
    P -->|是| Q["组装并输出预览 body"]
    P -->|否| B{"指定 clone_from？"}
    B -->|否| C["按规格明细核对图片，飞书商品复查属性模版名称"]
    C -->|失败| T["停止并返回错误清单，由应用回写数据异常"]
    C -->|通过| D{"有待核对的属性名？"}
    D -->|是| E["创建或复用草稿，查询拼多多类目属性表"]
    E -->|属性缺失或读取失败| T
    E -->|通过| F["上传筛选后的素材"]
    D -->|否| N["上传素材后创建或复用草稿"]
    F --> G["解析属性、规格、运费并组装商品表单"]
    N --> G
    G --> H["edit 保存草稿"]
    H --> U["满足条件时保存详情装修楼层"]
    B -->|是| M["复制已有商品提交单并局部更新"]
    U --> I{"do_submit？"}
    M --> I
    I -->|否| J["返回草稿报告"]
    I -->|是| K["submit 正式提交"]
    K --> V{"启用 verify？"}
    V -->|是| L["检查商品页面与后台素材状态"]
    V -->|否| R["返回提交报告"]
    L --> R
```

- 预览和正式上架都按「规格参数N-选择」的值核对去掉扩展名的文件名。单个参数「14片」对应 `14片.jpg`，多维参数「红」和「L」对应 `红-L.png`。名称中的空格、括号、连字符原样保留。已绑定图床地址的行沿用原图，其余行逐一查找同名图。多图忽略，缺图停止，重复路径不能补缺。没有规格的商品无需提供规格图。
- 常规路径用 `gallery` 的 `type=1` 和 `type=2` 分别写轮播图和详情图。素材目录分流后，详情第一张取电脑主图首张。能取得实际尺寸的图片会组装进 `decorationDetail`，`edit` 成功后按 `PDD_DETAIL_VIA_DECORATION`（默认开启）调用独立装修保存。装修结果见报告的 `decoration_save`。
- 图中的预览来自应用入口或 `auto_run` 的 `dry_run`。它使用占位图 URL，跳过上传、保存草稿和正式提交，但组装时仍可能查询平台或登记规格值。命令对照见 [预览请求和保存草稿](README.md#预览请求和保存草稿)。
- 当前常规和克隆路径都把校验结果放进 `report.verify`，随后仍将 `report.ok` 设为成功。排查时分别看 `submitted`、`verify.state`、`verify.ok` 和飞书回写结果。

## 逐文件功能

### 根目录

| 文件 | 职责 |
| --- | --- |
| [`.env.example`](../.env.example) | 拼多多配置示例，列出会话、浏览器和任务相关配置项。 |
| [`__init__.py`](../__init__.py) | 对外导出客户端、登录、会话、素材和发布接口。 |
| [`__main__.py`](../__main__.py) | 把 `python -m pdd` 转交给 CLI。 |
| [`cli.py`](../cli.py) | 解析和执行登录、会话、接口调试、素材、商品管理及发布命令。 |
| [`platforms/pdd/client.py`](../../../platforms/pdd/client.py) | 封装 HTTP Session、请求头、请求节流、响应校验与 Cookie 持久化。 |
| [`platforms/pdd/login.py`](../../../platforms/pdd/login.py) | 探测登录态，协调浏览器登录并保存 Session。 |
| [`platforms/pdd/anti_content.py`](../../../platforms/pdd/anti_content.py) | 定义商家后台请求凭证对象及其来源、读取和缓存接口。 |
| [`platforms/pdd/category.py`](../../../platforms/pdd/category.py) | 读取并维护本地类目映射，将类目文本转为类目 ID。 |
| [`platforms/pdd/category_online.py`](../../../platforms/pdd/category_online.py) | 查询线上类目树，逐级解析类目路径及 ID。 |
| [`platforms/pdd/attr.py`](../../../platforms/pdd/attr.py) | 拉取类目属性模板，把业务属性转换为 `goods_properties`。 |
| [`platforms/pdd/spec.py`](../../../platforms/pdd/spec.py) | 查询规格名、登记规格值并生成多维 SKU 组合。 |
| [`platforms/pdd/galerie.py`](../../../platforms/pdd/galerie.py) | 获取图片上传配置并上传至商品图床。 |
| [`platforms/pdd/decorate.py`](../../../platforms/pdd/decorate.py) | 读取图片尺寸、构建详情楼层，封装独立的详情装修保存与读取。 |
| [`platforms/pdd/material.py`](../../../platforms/pdd/material.py) | 查询商品素材和审核状态，管理素材中心条目及短标题。 |
| [`platforms/pdd/goods.py`](../../../platforms/pdd/goods.py) | 检查商品页面和后台素材，返回在线、审核中等校验结果。 |
| [`platforms/pdd/goods_admin.py`](../../../platforms/pdd/goods_admin.py) | 查询商品和提交单，封装上下架与改价操作。 |

### publish

| 文件 | 职责 |
| --- | --- |
| [`platforms/pdd/publish/__init__.py`](../../../platforms/pdd/publish/__init__.py) | 汇总草稿和提交协议的导出。 |
| [`applications/pdd_publish/src/workflow.py`](../../../applications/pdd_publish/src/workflow.py) | 生产单笔链路的编排入口。负责取数、字段归一化、准备会话与素材、解析类目，并调用 pipeline 或生成预览。 |
| [`applications/pdd_publish/src/pipeline.py`](../../../applications/pdd_publish/src/pipeline.py) | 处理图片、草稿、价格和 SKU、表单组装、保存、提交、校验和报告，也包含克隆路径。 |
| [`platforms/pdd/publish/commit.py`](../../../platforms/pdd/publish/commit.py) | 定义草稿、SKU 和图库模型，构造请求体并调用新建、复制、编辑、提交相关接口。 |
| [`platforms/pdd/publish/_template.py`](../../../platforms/pdd/publish/_template.py) | 保存商品提交基础请求体 `BASE_BODY`，供表单构造复用。 |
| [`applications/pdd_publish/src/feishu.py`](../../../applications/pdd_publish/src/feishu.py) | 复用公共飞书和抖店准备能力，定位商品记录、准备附件并回写发布结果。 |
| [`applications/pdd_publish/src/taskparam.py`](../../../applications/pdd_publish/src/taskparam.py) | 将上游任务字段归一成拼多多发布字段。 |
| [`platforms/pdd/publish/images.py`](../../../platforms/pdd/publish/images.py) | 识别商品素材目录并分流主图、详情图、规格图、白底图。 |
| [`platforms/pdd/publish/freight.py`](../../../platforms/pdd/publish/freight.py) | 查询运费模板并将名称转换为 `cost_template_id`，含兜底映射。 |

### session

| 文件 | 职责 |
| --- | --- |
| [`platforms/pdd/session/__init__.py`](../../../platforms/pdd/session/__init__.py) | 导出会话导入、存储和监听能力。 |
| [`platforms/pdd/session/store.py`](../../../platforms/pdd/session/store.py) | 管理账号别名、Session 文件和元数据，提供 Cookie 合并、原子写入及文件锁。 |
| [`platforms/pdd/session/import_cookies.py`](../../../platforms/pdd/session/import_cookies.py) | 从 Cookie 请求头或浏览器导入会话，转换为客户端可读取的格式。 |
| [`platforms/pdd/session/refresh.py`](../../../platforms/pdd/session/refresh.py) | 按店铺绑定刷新会话，提供单店和批量刷新入口。 |
| [`platforms/pdd/session/watcher.py`](../../../platforms/pdd/session/watcher.py) | 监听配置中的浏览器会话，检测并更新本地 Cookie 存储。 |
| [`platforms/pdd/session/_shop_directory.py`](../../../platforms/pdd/session/_shop_directory.py) | 读取飞书中的店铺和账号目录，为绑定和会话刷新提供信息。 |
| [`platforms/pdd/session/_shop_browser.py`](../../../platforms/pdd/session/_shop_browser.py) | 封装店铺身份探测、会话快照以及浏览器登录交互。 |
| [`platforms/pdd/session/_slider.py`](../../../platforms/pdd/session/_slider.py) | 为浏览器登录模块提供滑块验证处理。 |

### data

| 文件 | 职责 |
| --- | --- |
| [`data/category_map.json`](../data/category_map.json) | 本地类目路径和 ID 映射，用于查找或兜底。 |
| [`data/pdd_cat_name_ids.json`](../data/pdd_cat_name_ids.json) | 类目名称到类目 ID 或层级 ID 的本地索引。 |
| [`data/property_map.json`](../data/property_map.json) | 本地属性及选项 ID 映射，供属性转换兜底。 |

### docs

| 文件 | 职责 |
| --- | --- |
| [`docs/README.md`](README.md) | 拼多多接口手册，记录字段、接口、示例与实测口径。 |
| [`docs/AGENT-INTERFACE.md`](AGENT-INTERFACE.md) | 接口和模块速查，含字段与错误码索引。 |
| [`docs/CATALOG-ATTR-ONLINE.md`](CATALOG-ATTR-ONLINE.md) | 线上类目树和属性模板的查询及映射说明。 |
| [`docs/examples/README.md`](examples/README.md) | 示例文件说明与运行方式。 |
| [`docs/examples/new_draft_milk_powder_box.py`](examples/new_draft_milk_powder_box.py) | 示例商品草稿脚本，配置为保存草稿，不正式提交。 |
| [`docs/examples/goods_commit.example.json`](examples/goods_commit.example.json) | 商品提交请求体示例，用于查看字段结构。 |

