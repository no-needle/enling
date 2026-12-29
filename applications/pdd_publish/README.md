# pdd_publish

## 输入与输出

- 应用标识为 `pdd_publish`。
- **输入**　单件 `task_param` 或 `task_params`，也可传飞书 `record_id`。试跑同时设置 `do_submit=false` 和 `dry_run=true`。
- **输出**　先检查 `ok`。`job`、`mode`、`report`、`login`、`feishu`、`goods_id`、`cdp_url`。
- **交接与写入**　正式执行可能提交商品、保存回执并回写飞书。用商品编号与平台回执核对结果。

进入解压后的 pdd_publish 目录，使用 Python 3.15 创建并激活独立虚拟环境。运行库 wheel 在 vendor 中，第三方依赖从 pip 源安装。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

开发时在 main.py 的 run(payload) 处设断点，从 tests 运行离线用例。本应用只读取同目录的 .env。请按 .env.example 填写实际运行所需的配置，避免提交凭据。拼多多设备仍需原有外部运行环境或已配置的服务。

在 Worker 上用 python -m taskhub_sdk install dist/pdd_publish-1.7.5.zip 安装。修改业务源码后同步升级 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `pdd_publish`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

在本应用的 `.env` 中配置商品表和应用标识。

## 业务代码位置

src/workflow.py 组织单品上架，src/pipeline.py 负责素材校验、创建草稿、提交和核验。飞书转换与回写在 src/feishu.py。平台请求与提交协议由拼多多 SDK 提供。
