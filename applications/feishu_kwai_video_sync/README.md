# feishu_kwai_video_sync

## 输入与输出

- 应用标识为 `feishu_kwai_video_sync`。
- **输入**　`shop_key` 或 `shop_info.shop_key`。可指定 `batch_id` 或 `start_date`、`end_date`，预览传 `dry_run=true`。
- **输出**　先检查 `ok`。`shop_key`、`total`、`created`、`updated`、`dry_run`。
- **交接与写入**　读取采集库完整快照，按视频业务键新增或更新飞书记录。预览只计算计划。

进入解压后的 feishu_kwai_video_sync 目录，使用 Python 3.15 创建并激活独立虚拟环境。运行库 wheel 在 vendor 中，第三方依赖从 pip 源安装。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

开发时在 main.py 的 run(payload) 处设断点，从 tests 运行离线用例。本应用只读取同目录的 .env。请按 .env.example 填写实际运行所需的配置，避免提交凭据。

在 Worker 上用 python -m taskhub_sdk install dist/feishu_kwai_video_sync-1.7.4.zip 安装。修改业务源码后同步升级 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `feishu_kwai_video_sync`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

## 业务代码位置

src/rules.py 定义本应用的筛选和写入规则。domains.kwai_sync 统一处理快照与同步回执。
