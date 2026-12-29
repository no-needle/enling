# 抖店上架独立工程

## 输入与输出

- 应用标识为 `doudian_publish`。
- **输入**　单件商品 `task_param`，兼容 `task_params` 或 `record_id`。试跑须在顶层传 `do_submit=false`。
- **输出**　先检查 `ok`。`job`、`mode`、`report`、`cdp_url`。延后审核时另有 `pending_review`。
- **交接与写入**　正式提交可能创建商品并回写飞书。仅在有待审回执时转入 `doudian_publish_check`。

本目录是开发单元。`src/publish.py` 解析任务并选择账号，`src/workflow.py` 编排单次上架。商品提交流程在 `src/pipeline.py` 和 `src/_browser_publish.py`，商品转换在 `src/feishu_product.py`。浏览器、平台接口、共享回执和数据库适配由 `vendor/` 内的版本化运行库提供。应用运行无需导入其他任务、Server 或 Worker。开发包自带内部依赖，首次安装第三方包需要可用的 pip 源。已验证 Windows x64、CPython 3.15。

## 独立开发

在解压出的 doudian_publish 目录运行以下 PowerShell 命令。可编辑安装后直接修改 src 中的代码，不用重新安装。

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m taskhub_sdk debug jobs/offline.json
.venv\Scripts\python -m unittest discover -s tests
.venv\Scripts\python -m taskhub_sdk build app.json
```

`jobs/offline.json` 使用“已上架”的虚拟商品验证跳过分支，关闭提交、回写和写库，无需账号。用 IDE 调试时选择项目的虚拟环境，模块选择 taskhub_sdk，参数填写 debug jobs/offline.json，工作目录设为本目录。想调试下游调用可在测试的模拟对象上打断点。普通 `--dry-run` 仍可能访问平台及素材服务。

## 配置和任务

真实任务请将本应用的 `.env.example` 复制为同目录的 `.env`，填写连接和抖店参数。凭据、设备状态和本地任务不随包分发。正式运行使用原设备的 Chrome、登录会话和店铺绑定。已在生产设备上调试时，显式将 `TASKHUB_RUNTIME_ROOT` 指向原设备项目根，复用现有回执和统一浏览器目录，不要为同一店铺另开空状态目录。

任务文件保留 `job=doudian_publish` 和 `payload`。单条商品填 `mode=once`、`task_params`，组合任务接受准备节点返回的 `task_param` 及 `prepared_upstream_task_id`。兼容 record_id。原有正式提交默认值保持开启，试跑显式在 payload 顶层关闭 do_submit、update_feishu 和 write_db。启用网关设置、飞书或数据库等功能时仍需对应的外部服务。不要用真实商品测试防重。

## 交付和部署

开发者修改业务代码后，同步递增 app.json 和 pyproject.toml 的应用版本。修改依赖时同步更新 requirements.lock 和清单的 dependencies。运行库升级需要更新对应的 wheel 和版本绑定。build 只收录清单声明的源码，生成 dist 下的 Worker ZIP。不要把开发包交给安装器。

在目标设备根目录执行以下命令，使用包含新版 SDK 的 Worker。按实际版本调整文件名。

```powershell
python -m taskhub_sdk install dist/doudian_publish-1.7.14.zip
python -m taskhub_sdk list
python -m scheduler
```

设备原有的配置、会话、浏览器目录和 .cache 下的防重回执留在设备根，不放入应用版本目录。网关与设备均启用独立审核时继续派发审核节点。仅安装上架包时使用原任务内核验，需配套升级网关。旧版本可通过 `python -m taskhub_sdk activate doudian_publish 版本号` 切换。提交结果未知先核查旧回执。

## 从主仓库生成开发包

首次从 Git 获取源码时，在仓库根运行 `python -m taskhub_sdk export applications/doudian_publish/app.json`，该命令生成本目录的 vendor wheel 和 dist 下的开发 ZIP。单独拿到开发 ZIP 的人无需主仓库。内部 SDK 由 taskhub_sdk 分别构建，pip 负责安装。工作区已有的 `python -m taskhub_sdk applications/<任务名>/jobs/任务文件.json` 优先使用安装版，独立工程使用 taskhub_sdk debug 调试当前源码。

## 依赖

requests 用于 HTTP，python-dotenv 加载配置，Playwright 连接浏览器，NumPy 与 OpenCV 提供现有图像处理依赖，PyMySQL 和 cryptography 提供数据库连接与认证。其余锁定项为这些库的传递依赖。SDK 使用标准库 tomllib 校验项目版本，zipfile 打包，venv 与 subprocess 创建并启动独立环境。离线测试使用 unittest 和 mock。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `doudian_publish`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

在本应用的 `.env` 中配置商品表和应用标识。

## 业务代码位置

src/publish.py 解析任务，src/workflow.py 编排单品和飞书记录，src/policies.py 管理发货时效和规格图校验。
