# 跨应用的业务能力

这里只放多个应用需要共同遵守的业务规则。应用通过各自锁定的 SDK 使用这些模块。目录采用 Python 命名空间包，允许独立安装其中一个组件。

| 模块 | 负责内容 | 发行包 |
| --- | --- | --- |
| product/settings.py | 解析商品表配置，供只查表的任务单独使用 | taskhub-product-settings |
| product 下的其余模块 | 商品读取、规格、素材准备和历史记录 | taskhub-product |
| doudian_publishing | 上架与审核共用的商品身份、回执和结果处理 | taskhub-doudian-receipts |
| pdd_profit | 拼多多采集路由、仓储与每日看板 | taskhub-pdd-profit、taskhub-pdd-status |
| kwai_video | 快手视频日期窗口、只读快照和采集写入 | taskhub-kwai-snapshots、taskhub-kwai-video |
| kwai_sync | 读取完整采集快照，协调飞书同步和回执防重 | taskhub-kwai-feishu |

单个任务的筛选条件、异常处理、执行顺序放在 applications 下。平台接口、登录态和请求实现仍由各平台目录维护。common 提供 HTTP、浏览器、数据库和采集仓储等通用能力。共享代码禁止导入应用。

修改共享实现后同步更新 [SDK 清单](../sdks/README.md) 和受影响应用的依赖锁，运行 `python -m scripts.audit_app_dependencies --write` 更新[依赖表](../applications/DEPENDENCIES.md)，再构建与验证受影响应用。
