# doudian_publish_check

## 输入与输出

- 应用标识为 `doudian_publish_check`。
- **输入**　必传 `pending_review` 对象，含 `product_id`、非空 `product`、`shop`。有记录编号时须一致。续查可带 `review_retry`。
- **输出**　先检查 `ok`。`job`、`report`，仍在等待时另有 `review_retry`。
- **交接与写入**　只查询原商品并按配置回写。调度中心延迟续查，禁止用重新上架代替审核。

在解压后的工程目录使用 Python 3.15 创建虚拟环境，激活后执行以下命令。第三方库由 pip 安装，内部依赖使用随工程提供的 wheel。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

在 main.py 的 run(payload) 设置断点调试。离线测试使用无效输入，不会访问真实平台。实际运行只需在本工程目录按 .env.example 配置 .env。不要把真实配置、会话或任务数据放入包内。重新发布时同步更新 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `doudian_publish_check`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

在本应用的 `.env` 中配置商品表和应用标识。

应用只依赖平台接口与 domains.doudian_publishing 中的共享回执，不导入上架应用。
