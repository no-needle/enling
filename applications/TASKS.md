# 任务 JSON（唯一入参）

本机从仓库根目录运行 `python -m taskhub_sdk <任务JSON路径>`。用 `*.local.json` 保存本机测试参数，首轮联调用只读的飞书商品准备任务。 [应用说明](README.md)

## 从旧任务入口迁移

根目录的 `apps` 包已移除。外部脚本、定时任务和 IDE 启动配置需要同步更新。任务名与 JSON 内的 `job`、`payload`、`env_packages` 保持原有含义。

| 原调用 | 现调用 |
| --- | --- |
| `python -m apps list` | `python -m taskhub_sdk list` |
| `python -m apps 路径.json` | `python -m taskhub_sdk 路径.json` |
| `python -m apps run 任务名 --payload ...` | `python -m taskhub_sdk run 任务名 --payload ...` |
| `from apps.registry import get_job, list_jobs, run_job` | `from taskhub_sdk.local import get_job, list_jobs, run_job` |
| `from apps.jobfile import load_job_file` | `from taskhub_sdk.jobfile import load_job_file` |

任务样例在各工程的 `jobs/` 下。可参考[调度信封](doudian_publish/jobs/dispatch.example.json)、[天猫商品准备](feishu_prepare_product/jobs/tmall_prepare_then_publish.example.json)和[天猫发布](tmall_publish/jobs/tmall_publish.example.json)。本机参数另存为 `*.local.json`，不要直接运行未经核对的发布样例。

天猫准备示例由 `feishu_prepare_product` 执行，按应用清单读取 `config/feishu`。如果以前复制过含 `tmall` 和 `doudian` 的旧示例，迁移时请检查 `env_packages`，保留自己的任务参数。

## 字段

- `job` 是任务注册名，可用 `python -m taskhub_sdk list` 查询。
- `payload` 是业务运行参数。提交、回写与 `cdp_url` 放在这个对象的顶层。完整的商品字段放在该入口要求的 `task_param` 或 `task_params` 中。
- `env_packages` 指定需要加载的业务包，选填。配置加载顺序为仓库根目录 `.env` 在前，列明的业务包 `.env` 在后。

## 发布参数与试跑

- **抖店。** 发布示例启用了正式提交和飞书回写。使用独立测试店铺，提供完整 `payload.task_params`，将 `mode` 设为 `once`，并将 `do_submit` 与 `update_feishu` 都改为布尔值 `false` 后再试跑。流程仍可能登录、下载和上传素材。只填记录 ID 的兼容入口仍可回写。网关自动生成抖店下游时会移除 `do_submit`，因此用直接建的发布任务验证试跑。 [抖店发布参数](doudian_publish/jobs/doudian_publish.example.json)
- **天猫。** 两份天猫示例都使用正式模式。仅验证登录、会话和类目页可设 `skeleton_only: true`。试保存草稿时，在测试店铺把实际发布任务的 `submit_mode` 改为 `warehouse_draft`、把 `update_feishu` 改为布尔值 `false`，再运行。仓库草稿会真实写入平台。 [天猫发布参数](tmall_publish/jobs/tmall_publish.example.json) · [飞书准备和下游参数](feishu_prepare_product/jobs/tmall_prepare_then_publish.example.json)
- **拼多多。** 提供测试商品参数，设置 `mode: "once"`、`dry_run: true`、`do_submit: false` 和 `update_feishu: false` 用于查看请求体。流程仍可能联网查类目和登记规格值。

## 调度

调度信封包含 `job` 和 `payload`，还带 `task_id` 和 `device_id`。独立 Windows Worker 将 `TASKHUB_BASE_URL` 设为 `https://taskhub.waai.space`，用 `python -m scheduler` 领取和回报。飞书工作流可通过生产管理 API 创建任务。本机 JSON 试跑仍使用本页开头的 `python -m taskhub_sdk`。 [调度信封字段示例](doudian_publish/jobs/dispatch.example.json) · [飞书工作流配置](../docs/飞书工作流创建TaskHub任务.md) · [Docker 生产部署](../docs/TaskHub环境安装与部署.md#server)

## 随应用提供的任务文件

本机执行统一使用 `python -m taskhub_sdk run 文件路径`。独立应用的 `main.py`、平台整单发布命令和插件管理工具不再提供独立任务命令。拼多多原始采集配置请放进 `payload`，保留示例的 `dry_run: true` 可做离线检查。真实采集前再按实际店铺填写配置。

- [拼多多采集离线预览](pdd_crawler/jobs/preview.example.json)

- [bianjie_goods_overview.example.json](bianjie_goods_overview/jobs/bianjie_goods_overview.example.json)
- [dispatch.example.json](doudian_publish/jobs/dispatch.example.json)
- [doudian_publish.example.json](doudian_publish/jobs/doudian_publish.example.json)
- [feishu_kwai_delivery_check.example.json](feishu_kwai_delivery_check/jobs/feishu_kwai_delivery_check.example.json)
- [feishu_kwai_video_sync.example.json](feishu_kwai_video_sync/jobs/feishu_kwai_video_sync.example.json)
- [tmall_prepare_then_publish.example.json](feishu_prepare_product/jobs/tmall_prepare_then_publish.example.json)
- [kwaixiaodian_video_collect.example.json](kwaixiaodian_video_collect/jobs/kwaixiaodian_video_collect.example.json)
- [tmall_publish.example.json](tmall_publish/jobs/tmall_publish.example.json)
