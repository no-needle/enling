# kwaixiaodian_video_page

## 输入与输出

- 应用标识为 `kwaixiaodian_video_page`。
- **输入**　由调度中心传 `batch_id`、`shop_info` 和单个 `item`，含 `day`、`number`、`size`、`total`。
- **输出**　先检查 `ok`。`batch_id`、`shop_key`、`page`、`day`、`total`。此处 `total` 是当前页条数。
- **交接与写入**　只写已登记的分片。重复任务复用已完成回执，不能凭单页结果认定整批完成。

进入解压后的 kwaixiaodian_video_page 目录，使用 Python 3.15 创建并激活独立虚拟环境。运行库 wheel 在 vendor 中，第三方依赖从 pip 源安装。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

开发时在 main.py 的 run(payload) 处设断点，从 tests 运行离线用例。本应用只读取同目录的 .env。请按 .env.example 填写实际运行所需的配置，避免提交凭据。

在 Worker 上用 python -m taskhub_sdk install dist/kwaixiaodian_video_page-1.7.4.zip 安装。修改业务源码后同步升级 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `kwaixiaodian_video_page`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

## 业务代码位置

src/workflow.py 负责本应用的采集编排，复用快手 SDK 的仓储和统一采集库。
