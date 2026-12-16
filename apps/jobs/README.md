# 任务 JSON（唯一入参）

本机从仓库根目录运行 `python -m apps <任务JSON路径>`。用 `*.local.json` 保存本机测试参数，首轮联调用只读的飞书商品准备任务。 [只读联调示例](../README.md)

## 字段

- `job` 是任务注册名，可用 `python -m apps list` 查询。
- `payload` 是业务运行参数。提交、回写与 `cdp_url` 放在这个对象的顶层。完整的商品字段放在该入口要求的 `task_param` 或 `task_params` 中。
- `env_packages` 指定需要加载的业务包，选填。配置加载顺序为仓库根目录 `.env` 在前，列明的业务包 `.env` 在后。

## 发布参数与试跑

- **抖店。** 发布示例启用了正式提交和飞书回写。使用独立测试店铺，提供完整 `payload.task_params`，将 `mode` 设为 `once`，并将 `do_submit` 与 `update_feishu` 都改为布尔值 `false` 后再试跑。流程仍可能登录、下载和上传素材。只填记录 ID 的兼容入口仍可回写。网关自动生成抖店下游时会移除 `do_submit`，因此用直接建的发布任务验证试跑。 [抖店发布参数](doudian_publish.example.json)
- **天猫。** 两份天猫示例都使用正式模式。仅验证登录、会话和类目页可设 `skeleton_only: true`。试保存草稿时，在测试店铺把实际发布任务的 `submit_mode` 改为 `warehouse_draft`、把 `update_feishu` 改为布尔值 `false`，再运行。仓库草稿会真实写入平台。 [天猫发布参数](tmall_publish.example.json) · [飞书准备和下游参数](tmall_prepare_then_publish.example.json)
- **拼多多。** 提供测试商品参数，设置 `mode: "once"`、`dry_run: true`、`do_submit: false` 和 `update_feishu: false` 用于查看请求体。流程仍可能联网查类目和登记规格值。

## 调度

调度信封包含 `job` 和 `payload`，还带 `task_id` 和 `device_id`。独立 Windows Worker 将 `TASKHUB_BASE_URL` 设为 `https://taskhub.waai.space`，用 `python -m scheduler` 领取和回报。飞书工作流可通过生产管理 API 创建任务。本机 JSON 试跑仍使用本页开头的 `python -m apps`。 [调度信封字段示例](dispatch.example.json) · [飞书工作流配置](../../docs/飞书工作流创建TaskHub任务.md) · [Docker 生产部署](../../docs/TaskHub环境安装与部署.md#server)
