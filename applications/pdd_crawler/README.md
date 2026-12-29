# pdd_crawler

## 输入与输出

- 应用标识为 `pdd_crawler`。
- **输入**　手动运行提供 `shop_id`，调度可从 `shop_info` 解析。可指定 `business_date`、`scopes[]`、`dry_run`。
- **输出**　先检查 `ok`。`status`、`shop_id`、`business_date`、`scopes`、`records`。实际采集可返回 `batches`、`batch_ids`、`login`。
- **交接与写入**　独立执行采集并登记批次。预览不生成真实采集回执。

进入解压后的 pdd_crawler 目录，使用 Python 3.15 创建并激活独立虚拟环境。运行库 wheel 在 vendor 中，第三方依赖从 pip 源安装。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

开发时在 main.py 的 run(payload) 处设断点，从 tests 运行离线用例。本应用只读取同目录的 .env。请按 .env.example 填写实际运行所需的配置，避免提交凭据。拼多多设备仍需原有外部运行环境或已配置的服务。

在 Worker 上用 python -m taskhub_sdk install dist/pdd_crawler-1.7.5.zip 安装。修改业务源码后同步升级 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `pdd_crawler`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。
