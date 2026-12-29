# 内部 SDK 独立构建

[应用专属配置、独立开发、签名分发与回滚](../docs/独立应用配置与发布.md)

[应用依赖表](../applications/DEPENDENCIES.md) 可从任务名跳到各个发行清单。每个 JSON 描述一个纯 Python wheel。name 是 pip 发行名，version 是独立版本，requires 锁定内部依赖，dependencies 锁定第三方包，files 逐项列出源码与必要静态数据。files 中使用安装路径，源码从各 SDK 自己的 src 目录读取。同一文件只能归属一个 SDK。

| 能力 | 发行名（省略 taskhub- 前缀） |
| --- | --- |
| 任务执行、网关和任务标识 | core、gateway、contracts、runtime、devtools、job-names |
| 数据库、采集快照、飞书和商品 | db、collection、feishu、product-settings、product |
| 浏览器、图片识别和短信 | browser、jfbym（可选）、sms、phone |
| 抖店、天猫、边界 BI | doudian、doudian-receipts、tmall、bianjie |
| 快手 | kwai-collect、kwai-video、kwai-snapshots、kwai-feishu |
| 拼多多 | pdd-session、pdd-publish、pdd-models、pdd-collect、pdd-profit、pdd-status |

## 公共 SDK 的开发与部署

公共实现位于 `sdks/<名称>/src/taskhub_<名称>/`。每个 `sdk.json` 独立声明文件、版本和依赖。平台协议和共享业务由各 SDK 的 src 目录维护。在仓库根目录执行 `python -m pip install --no-deps -e .` 注册源码路径。签名应用的设备运行库归 signed，构建工具归 devtools。

| Python 包 | 职责 | 直接依赖的内部 SDK |
| --- | --- | --- |
| taskhub_gateway | 网关客户端、任务租约 | 无 |
| taskhub_core | 配置、日志、环境隔离 | gateway |
| taskhub_db | MySQL 访问与关键词 SQL | core |
| taskhub_collection | 批次、快照、分片与回执，[建表 SQL](collection/src/taskhub_collection/sql/schema.sql) | db |
| taskhub_browser | Chrome、CDP、网络监听 | core |
| taskhub_sms | 企业验证请求与旧库轮询 | db |
| taskhub_phone | 蜂鸟云号客户端与人工验证流程 | browser、sms |
| taskhub_feishu | 飞书鉴权、表格、媒体和通知 | core |
| taskhub_jfbym | 旧云码服务客户端，按需安装 | core |

在项目虚拟环境执行 `python -m pip install --no-deps -e .` 注册公共源码路径。另行安装所需第三方依赖。SDK 新增、移动或删除后重新安装。部署验证使用另一个干净的虚拟环境，避免工作区掩盖漏打包的文件。

以浏览器 SDK 为例，运行 `python -m enling_adk sdk sdks/browser/sdk.json` 后只会构建 browser、core、gateway。将 dist/sdks 交给独立工程，在工程虚拟环境执行 `python -m pip install --find-links ./sdks taskhub-browser==1.6.0`。由 pip 安装第三方依赖，离线环境需另备对应平台的第三方 wheel。

导出应用后，解压开发包，进入含 app.json 的目录，执行 `python -m pip install -r requirements.txt`，再执行 `python -m enling_adk build app.json`。开发包包含内部 wheel，设备执行包不带开发工具。设备安装使用 `python -m taskhub_sdk install <应用包路径>`。凭据在目标环境单独配置。

## 示例

在仓库根使用已安装项目依赖的 Python 执行以下命令。第一条只构建抖店 SDK 及其依赖，结果在 dist/sdks。第二条为应用打包对应的 wheel 和开发源码。第三条检查内部导入、文件归属、应用锁、工作流节点和套件版本。

```powershell
python -m enling_adk sdk sdks/doudian/sdk.json
python -m enling_adk export applications/doudian_publish/app.json
python -m scripts.audit_app_dependencies
```

单独使用 SDK 时，在空虚拟环境运行 `python -m pip install --find-links dist/sdks taskhub-doudian==1.6.0`。第三方依赖需要匹配 Python 版本的 pip 源或本地缓存。开发工程从 vendor 安装 SDK。独立构建从已安装的 wheel 元数据读取清单，无需其他应用或主仓库。

## 升级

1. 在源码仓库修改 SDK 后升级其 version，按依赖顺序同步依赖方的 requires 和版本。相同输出目录已有同名同版但内容不同的 wheel 时构建会中止。应保留发布归档，企业发行库支持按版本保存和下载。
2. 更新应用的 sdk 直接依赖，在工程目录执行 `python -m enling_adk lock`。升级应用版本和包含它的套件版本，执行 `python -m scripts.audit_app_dependencies --write`。
3. 同一源码树每个 SDK 只维护一个当前版本。保留旧版开发 ZIP 可在独立环境重建旧应用。已安装应用继续使用自己的副本，构建 SDK 不会更新线上 Worker。
4. 发布前在独立环境执行离线测试和安装自检。压缩包摘要用于比较内容，分发时仍需验证来源。

构建使用标准库 zipfile 写归档，hashlib、base64 生成 wheel 文件清单摘要，importlib.metadata 读取安装元数据。应用第三方依赖用途见[开发说明](../applications/README.md)。

## 商品表迁移

在各应用自己的 .env 内填写飞书身份、商品库应用标识、商品表及所需的规格、历史和素材标识。新字段任一非空就要求应用标识和商品表成对出现，未填写的可选字段不会从旧抖店表补齐。进程的非空同名值优先。

普通查询仍读 FEISHU_QUERY_*。上架范围查询优先读商品配置，未启用时沿用 FEISHU_QUERY_*。准备节点未启用新配置时只读取旧 DOUDIAN_FEISHU_* 商品字段。新旧设备并行期间要确认查询、准备和回写指向同一目标，天猫与拼多多的显式平台表设置仍优先。切换配置前先处理在途商品，保留设备会话和回执。
