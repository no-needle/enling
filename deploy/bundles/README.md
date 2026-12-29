# 任务与套件

[查看每个应用的输入、输出和下游交接](../../applications/输入输出.md)。签名交付的应用通过企业分发库单独安装。

所有套件都可以在仓库根执行 `python -m taskhub_sdk bundle deploy/bundles/套件名.json` 构建。在 Worker 执行 `python -m taskhub_sdk install dist/套件名-版本号.zip` 安装。单个应用用 `python -m taskhub_sdk build applications/任务名/app.json` 生成安装包。需要源码调试时把 build 改为 export。套件只分发应用，安装不会创建业务任务。

| 场景 | 套件名 | 应用与设备分工 |
| --- | --- | --- |
| 公共数据机 | publish_upstream | feishu_query_records 查询，feishu_prepare_product 逐条准备商品 |
| 抖店设备 | doudian_publish_nodes | doudian_publish 上架，doudian_publish_check 在同设备审核 |
| 天猫设备 | 直接构建 `applications/tmall_publish/app.json` | tmall_publish |
| 拼多多设备 | 直接构建 `applications/pdd_publish/app.json` | pdd_publish |
| 单机自动上架 | doudian_auto_publish、tmall_auto_publish、pdd_auto_publish | 任一平台应用加公共数据节点 |
| 飞书链接 | feishu_links | feishu_link_split 加公共数据节点，保留原裂变回执与下游创建方式 |
| 拼多多利润 | pdd_profit | pdd_daily_plan 读取配置并拆分，pdd_daily_unit 按店铺范围执行，pdd_daily_feishu_sync 将成功单元的数据同步至飞书，pdd_crawler 也可单独采集 |
| 快手采集 | kwai_collection | kwaixiaodian_video_collect 首页和 kwaixiaodian_video_page 分页，同机共享会话 |
| 快手飞书 | kwai_sync | feishu_kwai_video_sync 和 feishu_kwai_delivery_check 各自读取完整快照 |
| 快手完整流程 | kwai_video | 快手采集与飞书四个应用 |
| 边界 BI | 单独安装 bianjie_goods_overview | 读取商品总览并写入统一采集库 |
| 全部普通应用 | all_applications | 适合集中验证，生产设备按需选择 |

套件版本按 deploy/bundles 目录下各自的清单发布。每个成员独立锁定版本，详见[应用依赖清单](../../applications/DEPENDENCIES.md)。

## 修改节点关系

- [商品节点登记](../../sdks/contracts/src/taskhub_contracts/workflows/product_nodes.json) 管理查询、裂变和商品准备的首次登记值。登记不会创建执行任务，也不会覆盖已有配置。
- [上架声明](../../sdks/contracts/src/taskhub_contracts/workflows/publishing.json) 定义渠道、平台、正式和试跑参数、初始登记值、回执处理和可选的审核任务及间隔。修改 defaults 不会覆盖管理员已保存的应用配置。
- [采集声明](../../sdks/contracts/src/taskhub_contracts/workflows/collection.json) 定义快手分页与下游开关、拼多多计划与采集单元、并发和浏览器需求。已有计划沿用数据库中的 fanout。
- 修改后运行 `python -m scripts.audit_app_dependencies`，将 taskhub_contracts 连同 JSON 同步至网关和调度设备并重启。任务参数不可指定新的处理器。新增回执类型、重试策略或协议字段时仍需实现对应的处理逻辑和测试。
### 采集成功后读取快照

在采集声明的 `jobs` 中给按店铺执行的单元增加 `on_success`。以下片段展示一个新单元和新下游，两个应用都要先有独立工程。计划节点仍按原有的 `fanout` 拆分单元。

```json
{
  "orders_unit": {
    "name": "订单采集单元", "limit": 3, "env": "orders", "browser": true,
    "routing": "item_shop",
    "on_success": {"job": "orders_sync", "mapping": "snapshot", "data_types": ["orders"]}
  },
  "orders_sync": {
    "name": "订单同步", "limit": 3, "env": "orders", "browser": false,
    "shop_credentials": false
  }
}
```

单元必须先完成统一采集库入库，再返回 `ok: true`。网关依据已保存的 `item` 核对店铺、运行编号、日期和类型。回执带有这些字段时必须一致。完整空快照也会触发同步，失败、跳过和重复确认不会新增任务。

下游需要能从统一库读取快照。只传递定位字段，不转发账号、原始采集数据或 Worker 指定的调度参数。下游关闭或关联失败时本轮单元失败，恢复后按原任务重试。此规则只支持一个无账号的终端任务，不能继续拆分或循环。原有快手分页、汇总与商品审核沿用各自协议。

## 安装包

- 新版分发工具支持 `python -m taskhub_sdk bundle deploy/bundles/all_applications.json --compact`。精简包在 dist/compact 下，需新版安装器。普通套件仍使用原先的 ZIP 格式。

## 三个平台上架

批量入口沿用 [抖店示例](doudian_auto_publish/README.md) 的管理 API。按平台替换 job、店铺编号、销售渠道和筛选条件。查询与准备设备可跨平台共用。即使数据设备没有上架应用，也能完成查询和准备。正式提交前务必核对条件，尤其是渠道和店名。

| job | product_query.submit 为 false | 为 true 及后续处理 |
| --- | --- | --- |
| doudian_publish | 不正式提交，禁用回写和业务写库 | 正式上架，待审核时按原设备能力拆分复查 |
| pdd_publish | do_submit 关闭且 dry_run 开启 | 正式上架，核验与回写沿用拼多多逻辑，未知结果先人工核对 |
| tmall_publish | **会在天猫保存仓库草稿**，禁用飞书回写和业务写库 | formal 正式上架，沿用天猫核验和回写 |

非正式模式仍可能登录、读取飞书及上传素材。只想离线测试时运行应用内的 unittest。原有单条参数、prepare_feishu、平台 CLI 和任务文件不需要迁移。套件中的平台应用不依赖飞书查询应用代码，仍可直接接收已准备好的商品。

## 采集设备

采集数据使用各应用 .env 的 MYSQL_COLLECTION_DATABASE，先按[采集库说明](../../sdks/collection/src/taskhub_collection/README.md)初始化数据库。快手缺少分页应用时首页会一次采完。若只需要采集，在任务中显式关闭 sync_video 和 check_delivery，避免派发未安装的飞书任务。飞书同步应用使用各自的 .env，不需要快手浏览器。

拼多多每日计划和单元分别在自己的 .env 配置相同的 PDD_DAILY_APP_TOKEN、PDD_DAILY_CONFIG_TABLE_ID 和 PDD_DAILY_LOG_TABLE_ID。计划应用的默认参数包含 fanout。手动传完整 payload 时保留 `"fanout":{"job":"pdd_daily_unit","field":"items"}`。采集与上架复用原有设备会话及外部运行环境。快手、拼多多和边界 BI 保持原有采集库流程。

## 兼容与升级

先部署包含 taskhub_contracts 的新版网关与 Worker，再安装应用。按[独立应用配置说明](../../docs/独立应用配置与发布.md)设置执行器和应用配置，保留设备登录状态。执行 `python -m taskhub_sdk list` 检查版本，运行 `python -m scheduler` 开始领单。完整源码设备只想领取已安装应用时设置 TASKHUB_INSTALLED_ONLY=1。已有安装指针可切换版本。安装不会给设备分配店铺权限或开通平台账号。

本目录涵盖 恩零 注册任务。[抖店类目模板](../../sdks/doudian/src/doudian/leimu/README.md) 通过 `python -m doudian leimu` 使用，未注册为 Worker 任务。
