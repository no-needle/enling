# feishu_prepare_product

## 输入与输出

- 应用标识为 `feishu_prepare_product`。
- **输入**　飞书商品 `record_id`，也可将记录对象放入 `source`。
- **输出**　先检查 `ok`。`task_param` 商品对象。已上架时返回 `report.skipped` 和 `report.skip_reason`，失败看 `error`、`retryable`。
- **交接与写入**　调度中心把商品对象交给对应平台。跳过时没有商品对象，不派发上架。

在解压后的工程目录使用 Python 3.15 创建虚拟环境，激活后执行以下命令。第三方库由 pip 安装，内部依赖使用随工程提供的 wheel。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

在 main.py 的 run(payload) 设置断点调试。离线测试使用无效输入，不会访问真实平台。实际运行只需在本工程目录按 .env.example 配置 .env。不要把真实配置、会话或任务数据放入包内。重新发布时同步更新 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `feishu_prepare_product`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

在本应用的 `.env` 中配置商品表和应用标识。

## 业务代码位置

main.py 决定任务结果与失败处理。商品读取、规格和素材准备由 domains.product 提供。

## 在仓库根目录构建配套 AI 技能包

```powershell
python scripts/build_app_skill.py applications/feishu_prepare_product --output .tmp/skills
python -m pytest -q tests/test_app_skill_bundle.py applications/feishu_prepare_product/tests
```

构建脚本用标准库 argparse 和 pathlib 定位工程，用 json 和 re 校验应用标识、版本和表单字段，用 zipfile 生成独立归档。应用版本取自 app.json，修改技能时单独更新 ai/agent.json 的 skill_version。测试使用 pytest，无需飞书凭据。当前归档供恩零插件后续加载，常规 Worker 构建不会自动分发该归档。
