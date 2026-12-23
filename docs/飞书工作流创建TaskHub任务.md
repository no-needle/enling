# 飞书工作流创建 TaskHub 上架任务

在飞书工作流中添加「发送 HTTP 请求」节点，可以用多维表格的商品记录创建 TaskHub 任务。Worker 先执行飞书数据准备，成功后再执行对应平台的上架任务。

上线前确认飞书工作流能访问 `https://taskhub.waai.space/`，已登记并启用对应应用，Worker 已在线且配置了读取多维表所需的飞书权限。 [TaskHub 生产部署与运维](TaskHub环境安装与部署.md#server)

## 1. 配置 HTTP 请求节点

| 配置项 | 填写方式 |
| --- | --- |
| 请求方法 | POST |
| 请求地址 | `https://taskhub.waai.space/api/admin/dispatch-tasks` |
| 请求参数（Params） | 留空 |
| 请求头 | `Content-Type: application/json` |
| 鉴权请求头 | `Authorization: Bearer <JWT>` 使用具备 `dispatch:write` 权限的账号令牌。受控工作流也可用 `X-Auth-Token` 配置 TaskHub Server 的网关口令。选择一种即可。 |
| 请求体（Body） | 选择 JSON，按以下示例填写 |

请求经公网 Nginx 和内网穿透到 Docker Web，再由 Web 转发给 Server。创建结果在「任务管理」中查看。`https://hub.waai.space/tasks` 供旧渠道队列流程使用，其鉴权配置独立管理。网关口令可绕过管理端角色权限，应限制节点配置的访问权限。将令牌保存在请求头配置中，避免写入 URL、请求体或日志。

## 2. 填写 JSON 请求体

以下以抖店为例。将尖括号中的内容替换为飞书工作流变量或实际配置。

```json
{
  "job": "doudian_publish",
  "prepare_feishu": true,
  "account_name": "<TaskHub 店铺管理中配置的登录账号>",
  "assign_device": true,
  "device_id": "<已绑定的 Worker 设备 ID>",
  "schedule_type": "immediate",
  "payload": {
    "record_id": "<触发记录的飞书记录 ID>",
    "link_no": "<触发记录的链接编号>",
    "shop": "<触发记录的商品店铺名>",
    "channel": "抖音"
  }
}
```

| 字段 | 取值和说明 |
| --- | --- |
| `job` | 必填，使用 TaskHub「应用管理」中已启用的应用标识 |
| `prepare_feishu` | 只有飞书记录、需要先取商品参数时填布尔值 `true` |
| `shop_key` | 可省略。推荐用 `payload.channel` + `payload.shop` 定位店铺，服务端自动写入对应编号。只传正式编号的旧请求仍有效 |
| `account_name` | 填该渠道、该店铺下已启用的完整登录账号。只有一个启用账号时可省略；多个账号时请明确指定 |
| `assign_device`、`device_id` | 指定一台 Worker 时，分别填 `true` 和实际设备 ID。若账号限制登录设备，该设备必须在允许列表内 |
| `payload.record_id` | 从飞书节点插入当前记录 ID。开启飞书准备时必填，通常以 `rec` 开头 |
| `payload.link_no` | 从飞书记录插入商品链接编号，便于后续定位 |
| `payload.shop` | 商品所对应的平台店铺名 |
| `payload.channel` | 使用下面的渠道值 |

| 平台 | `job` | `payload.channel` |
| --- | --- | --- |
| 抖店 | `doudian_publish` | 抖音 |
| 天猫 | `tmall_publish` | 天猫 |
| 拼多多 | `pdd_publish` | 拼多多 |

同一工作流支持多个平台时，可以按渠道建分支，每个分支使用对应的应用、渠道、店铺名和登录账号。如果飞书前置节点返回的是关联记录数组，应先遍历所需记录，再将单条记录 ID 传入请求体。

同名店铺按渠道区分。例如天猫和抖音都登记了「测试旗舰店」，抖音任务只需传 `"channel": "抖音", "shop": "测试旗舰店"`，不必手动拼接渠道后缀。也可在请求体顶层传 `channel` 和 `shop`（或 `shop_name`）。两处都填时须保持一致。

旧工作流把店铺原名填在 `shop_key` 时，提供渠道即可按同渠道店名匹配。其他显式编号与渠道、店名冲突时返回 HTTP 400。匹配不到、匹配不唯一或店铺停用时，任务不会入队。创建成功后核对响应顶层的 `shop_key` 和 `account_name`，飞书准备和下游上架沿用同一店铺编号。

## 3. 可选调度参数

以下参数与 `job` 同级。

| 字段 | 用法 |
| --- | --- |
| `device_ids` | 多台候选设备的字符串数组，配合 `assign_device: true`。一条任务由其中一台符合条件的设备领取 |
| `assign_device` | 默认 `false`。不限制具体设备时可省略，店铺账号的登录设备约束仍适用 |
| `priority` | 默认 `0`，数值越大优先级越高 |
| `schedule_type` / `schedule_expr` | 默认 `immediate`。定点一次用 `once_at` 和带时区的 ISO 时间。周期任务用 `cron` 和五段表达式 |
| `expires_at` / `expire_in_sec` / `expire_preset` | 显式到期时间、相对秒数、快捷规则，按此前后顺序取值。快捷规则为 `never` 或 `next_midnight`，默认不设过期 |
| `env_packages` | 通常省略，使用已登记应用的环境包 |
| `upstream` | 自定义上游任务配置。使用内置飞书准备时省略 |

## 4. 判断创建结果

请求返回 HTTP 200 后，可以把响应中的 `task_id` 写回飞书记录，记录已创建的任务。启用 `prepare_feishu` 时，返回的 ID 对应 **飞书准备任务**。准备成功后才会生成上架任务，可以在 TaskHub 查看上下游关系。HTTP 200 表示任务已创建，最终上架结果以执行状态为准。

| 现象 | 排查 |
| --- | --- |
| HTTP 400 | 查看响应 `detail`，检查应用是否启用、飞书记录 ID 是否有效、店铺和账号是否匹配、设备是否允许登录 |
| HTTP 401 或 403 | 核对生产入口的网关令牌，或核对 JWT 有效期和 `dispatch:write` 权限 |
| HTTP 422 | 检查请求体是否是 JSON，布尔值和数组是否按对应类型传入 |
| 飞书无法连接生产入口 | 从工作流运行侧核对域名可达性和 HTTPS 证书，再检查公网 Nginx、内网穿透及 Docker Web 的 `/api/` 转发 |
| 创建成功后一直排队 | 检查设备是否在线，账号是否允许该 Worker 登录 |
| 创建请求超时 | 先去任务管理确认同一记录是否已经入队，再决定是否重发，避免重复创建 |

## 代码参考

- 请求参数定义见 `taskhub_server/app/models.py` 中的 `AdminCreateDispatch`。
- 创建任务入口见 `taskhub_server/app/routers/admin.py` 中的 `admin_create_dispatch`。
- 飞书准备与下游配置见 `taskhub_server/app/store.py` 中的 `create_feishu_preparation`。
