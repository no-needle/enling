# 抖店自动上架

## 应用边界

| 节点 | 输入与输出 | 部署建议 |
| --- | --- | --- |
| feishu_query_records | 读取飞书商品表，按店铺校验整批结果，只传记录编号及范围 | 公共数据机 |
| feishu_prepare_product | 按记录读取商品、规格和属性，交付 task_param | 公共数据机或另一台数据机 |
| doudian_publish | 接收商品参数，在本机下载素材并处理上架 | 店铺登录设备 |
| doudian_publish_check | 仅在收到待审核回执时查询原商品并回写 | 原提交设备 |

套件清单只指定安装版本。网关通过 [平台登记](../../../sdks/contracts/src/taskhub_contracts/publishing.py) 和任务回执决定下一步。公共上游不导入平台应用。天猫和拼多多已复用同一对上游节点，提交和回写在各自应用内完成。新增后续类型需要在网关实现回执校验、路由、重试和防重，并补测。其他平台的非正式模式请先阅读[差异说明](../README.md)。

## 安装

先升级网关和调度器，按[部署说明](../../../applications/README.md)配置设备。开发机从仓库根构建所需的包。

```powershell
python -m taskhub_sdk bundle deploy/bundles/doudian_auto_publish.json
python -m taskhub_sdk bundle deploy/bundles/publish_upstream.json
python -m taskhub_sdk bundle deploy/bundles/doudian_publish_nodes.json
```

| 目标 | 在对应 Worker 执行 |
| --- | --- |
| 单机全流程 | `python -m taskhub_sdk install dist/doudian_auto_publish-1.7.5.zip` |
| 分机的公共数据端 | `python -m taskhub_sdk install dist/publish_upstream-1.7.4.zip` |
| 分机的抖店端 | `python -m taskhub_sdk install dist/doudian_publish_nodes-1.7.5.zip` |

两台数据机也可以分别安装查询和准备包。完整包仍携带上游 ZIP，已有公共数据机时只需给平台机器分发平台包。同一 Worker 的同版本相同内容会复用，同版本内容不同会拒绝安装。各设备执行 `python -m taskhub_sdk list` 核对版本，再执行 `python -m scheduler`。

各数据应用在自己的 `.env` 配置 FEISHU_APP_ID、FEISHU_APP_SECRET。查询机和准备机在 各应用自己的 `.env` 配置同一组 PRODUCT_FEISHU_APP_TOKEN、PRODUCT_FEISHU_PRODUCT_TABLE 和需要的规格、历史表。普通列表查询仍使用 查询应用 .env 中的 FEISHU_QUERY_*。抖店端按原上架要求配置店铺、飞书、素材和浏览器。单独开发时执行 `python -m taskhub_sdk export applications/feishu_query_records/app.json`，替换应用名即可导出其他节点，在解压出的应用目录按 README 安装和测试。

## 创建任务

沿用管理端鉴权，向 `POST /api/admin/dispatch-tasks` 发送以下 JSON。请按实际店铺、设备和飞书字段替换示例。单机时三个设备位置填相同编号。

```json
{
  "job": "doudian_publish",
  "shop_key": "dy",
  "assign_device": true,
  "device_ids": ["pub"],
  "prepare_device_ids": ["prep"],
  "product_query": {
    "device_ids": ["query"],
    "filter": "AND(CurrentValue.[销售渠道]=\"抖音\",CurrentValue.[销售店铺]=\"示例_抖音\",CurrentValue.[上架状态]=\"待上架\")",
    "submit": false
  }
}
```

- 必须显式选择 submit。false 会访问真实数据和上架环境，但关闭正式提交、飞书回写和业务写库。true 用于正式上架。批量模式不能混传单条 payload。
- 查询结果中店名必须与登记店名或“店名_渠道”一致。渠道、店铺或待上架状态不符合时整批停止。空结果正常结束。准备后再次核对编号和商品范围，单条异常不派发该商品。
- 查询和准备设备不接收店铺账号。相同请求在该组仍有活动任务时复用已有入口。不同筛选条件可能命中同一商品，避免并发发送重叠批次。
- 抖店已提交且仍在审核时，支持独立审核的设备会在约 30 秒后复查。重试只查原商品。缺少独立审核能力时沿用任务内处理。
- 原有完整参数上架和单条 prepare_feishu 保持原用法。单条任务可显式传 prepare_device_ids 将准备移到数据机，省略时继承原路由。
