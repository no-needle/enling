# tmall_publish

## 输入与输出

- 应用标识为 `tmall_publish`。
- **输入**　传 `task_param`、`task_params` 或 `record_id`。有 `prepared_upstream_task_id` 时须带 `task_param`。默认正式提交，草稿用 `submit_mode=warehouse_draft`。
- **输出**　先检查 `ok`。上架路径返回 `shop`、`status`、`submit_mode`、`draft`，可含 `feishu`、`db`、`result_path`。跳过时看 `skipped`。
- **交接与写入**　无商品或 `skeleton_only=true` 走基础检查。草稿可能上传素材，不能将其视为正式发布。

进入解压后的 tmall_publish 目录，使用 Python 3.15 创建并激活独立虚拟环境。运行库 wheel 在 vendor 中，第三方依赖从 pip 源安装。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

开发时在 main.py 的 run(payload) 处设断点，从 tests 运行离线用例。本应用只读取同目录的 .env。请按 .env.example 填写实际运行所需的配置，避免提交凭据。

在 Worker 上用 python -m taskhub_sdk install dist/tmall_publish-1.7.4.zip 安装。修改业务源码后同步升级 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `tmall_publish`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

在本应用的 `.env` 中配置商品表和应用标识。

## 业务代码位置

src/workflow.py 串联上架流程。商品输入、运费、素材、会话和提交校验分别维护在 src 下的独立模块。

飞书商品映射与回写分别在 src/feishu_map.py、src/feishu_writeback.py，规格库适配在 src/spec_db.py。
