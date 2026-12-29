# feishu_link_split

## 输入与输出

- 应用标识为 `feishu_link_split`。
- **输入**　模板的 `record_id`，兼容 `记录id`。同时提供时两者必须相同。
- **输出**　先检查 `ok`。`record_id`、`状态`、`total`、`items[]`、`skipped_shops`。每项含 `shop`、明细 `record_id`、`task_id`。
- **交接与写入**　创建飞书明细并记录派发回执。`skipped` 和 `reason` 表示跳过，此时不要重复建单。

进入解压后的 feishu_link_split 目录，使用 Python 3.15 创建并激活独立虚拟环境。运行库 wheel 在 vendor 中，第三方依赖从 pip 源安装。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

开发时在 main.py 的 run(payload) 处设断点，从 tests 运行离线用例。本应用只读取同目录的 .env。请按 .env.example 填写实际运行所需的配置，避免提交凭据。

在 Worker 上用 python -m taskhub_sdk install dist/feishu_link_split-1.7.4.zip 安装。修改业务源码后同步升级 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `feishu_link_split`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

在本应用的 `.env` 中配置商品表和应用标识。
