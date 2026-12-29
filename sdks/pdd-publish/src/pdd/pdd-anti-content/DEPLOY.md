# pdd-anti-content 部署与接入说明

本文面向后续维护的 AI、开发人员和运维人员，目标是按步骤完成部署、接入、验证和排障。

## 1. 先回答：其他应用需要单独启动 worker 吗？

### 进程内模式（默认，当前拼多多业务统一使用）

**不需要手动启动 worker。**

- Python 进程第一次需要 `anti-content` 时（包括图片取签、商品查询、类目/属性查询、提交前刷新等），`pdd/anti_content.py` 会懒加载本项目的 Python 适配器。
- 适配器自动执行 `node generator/cli.js --batch`，启动一个常驻 Node worker。
- 同一 Python 进程内的多次取签复用这个 worker，但每次生成新的 `anti-content`。
- Python 进程退出时通过 `atexit` 关闭 worker。
- 每个独立的 Python 进程各有一个 worker；多个进程不会共享。

因此，只运行当前仓库里的 Python 任务时，不需要额外启动服务，也不需要设置 Docker。宿主环境需要有 Node，并且本项目目录已执行 `npm ci`。

### HTTP + Docker 模式（可选，多个应用共享时使用）

当多个应用、多个容器或不同的 Python 进程需要共用同一个生成器时，可以启动本项目的 Docker HTTP 服务。HTTP 模式下：

- 应用不需要 Node，也不需要本项目目录的 `node_modules`。
- 所有应用向同一个服务发送 `POST /generate`。
- 服务进程内保留一个 Node/jsdom 生成器；每个请求都会生成新的 `anti-content`。
- 应用侧设置 `PDD_ANTI_SERVICE_URL` 后，会自动走远程服务，不再启动进程内 Node worker。

## 2. 两种模式怎么选

| 场景 | 推荐模式 | 需要配置 |
|---|---|---|
| 只有当前 Python 上架任务，宿主机已装 Node | 进程内模式 | `npm ci`，无需额外服务 |
| 多个 Python 进程或应用需要共享 | HTTP + Docker | 启动本服务，应用设置 `PDD_ANTI_SERVICE_URL` |
| 应用运行在容器内，不想安装 Node | HTTP + Docker | 应用和本服务在同一 Docker 网络，或用内网地址 |
| 只想验证生成器本身 | 命令行 | `node generator/cli.js --json` 或 `npm test` |

注意：**不要同时把多个应用配置成各自启动服务但共用同一个端口**。每个应用进程只在使用进程内模式时各自拥有独立 worker；共享场景推荐统一使用 HTTP 服务。

## 3. Docker 服务部署

所有命令默认在仓库根目录的 `platforms/pdd/pdd-anti-content/` 下执行。

### 3.1 前置条件

- Docker Engine 和 Compose v2（命令为 `docker compose`）。
- 构建时需要能执行 `npm ci`，因此构建机需要访问 npm 源，或配置 `NPM_REGISTRY`。
- 容器运行时需要访问 `https://mms.pinduoduo.com/api/server/_stm`；服务不需要拼多多 Cookie 或账号。
- 宿主机或内网防火墙允许应用访问映射端口。

### 3.2 配置

```bash
cd platforms/pdd/pdd-anti-content
cp .env.example .env
```

编辑 `platforms/pdd/pdd-anti-content/.env`：

```dotenv
# 只给本机应用调用时保持回环地址；跨机调用改成内网地址并配防火墙
PDD_ANTI_BIND=127.0.0.1
PDD_ANTI_HTTP_PORT=18089
# 可选；留空表示不做请求头令牌校验
PDD_ANTI_SERVICE_TOKEN=
# 可选；构建时 npm 镜像源
NPM_REGISTRY=
```

说明：

- 容器内部端口固定为 `8080`。
- `PDD_ANTI_HTTP_PORT` 是宿主机映射端口，不是容器内端口。
- `.env` 已被仓库忽略，不要把真实令牌提交到 Git。
- 服务本身不需要保存状态，没有必须挂载的数据卷。

### 3.3 启动和检查

```bash
cd platforms/pdd/pdd-anti-content
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 pdd-anti-content
```

正常时日志应包含：

```text
pdd-anti-content service listening on 0.0.0.0:8080
```

健康检查：

```bash
curl -fsS http://127.0.0.1:18089/health
```

预期返回：

```json
{"ok":true,"service":"pdd-anti-content"}
```

Windows PowerShell 可用：

```powershell
Invoke-RestMethod http://127.0.0.1:18089/health
```

### 3.4 生成接口验证

不传 `server_time` 时，服务会请求拼多多服务器时间；也可以传固定时间做本地验证：

```bash
curl -fsS -X POST http://127.0.0.1:18089/generate \
  -H "Content-Type: application/json" \
  -d '{"server_time":1797900336304}'
```

如果服务端设置了 `PDD_ANTI_SERVICE_TOKEN`，请求必须带：

```bash
curl -fsS -X POST http://127.0.0.1:18089/generate \
  -H "Content-Type: application/json" \
  -H "X-Anti-Token: <与服务端相同的令牌>" \
  -d '{"server_time":1797900336304}'
```

成功响应结构：

```json
{
  "ok": true,
  "anti_content": "<新生成的字符串>",
  "server_time": 1797900336304,
  "referer": "https://mms.pinduoduo.com/goods/category?id=1",
  "user_agent": "Mozilla/5.0 ... Chrome/159.0.0.0 Safari/537.36"
}
```

验证要点：

1. `ok` 为 `true`，`anti_content` 非空。
2. 用相同 `server_time` 连续请求两次，两次 `anti_content` 应不同，因为生成包含每次的随机/环境状态。
3. `/health` 只表示 HTTP 进程存活；真正验证生成能力要调用 `/generate`。

### 3.5 应用接入

在**应用进程的环境变量**中设置服务地址：

```dotenv
PDD_ANTI_SERVICE_URL=http://127.0.0.1:18089
PDD_ANTI_SERVICE_TOKEN=<如果服务端设置了同一个令牌，否则留空>
PDD_ANTI_SERVICE_TIMEOUT_SEC=15
```

`PDD_ANTI_SERVICE_URL` 填服务根地址即可，代码会自动拼接 `/generate`。填完整的 `.../generate` 也可以识别。

应用和 Docker 服务位于同一个 Docker Compose 网络时，地址可写成：

```dotenv
PDD_ANTI_SERVICE_URL=http://pdd-anti-content:8080
```

当前仓库的 Python 业务读取环境变量的方式：

- `python -m pdd ...`、`applications` 任务通常经 `common.envload.load_envs("pdd")` 加载根目录 `.env` 和 `config/pdd/.env`。
- 因此当前任务的常规做法是把上述变量写入 `config/pdd/.env`。
- 其他独立应用请写入它自己的 systemd、Docker Compose 或启动环境，不能假设它会自动读取本仓库的 `config/pdd/.env`。
- 修改后要**重启对应任务或调度进程**，仅保存文件不会刷新已运行进程的环境变量。

设置后验证 Python 客户端是否会走远程服务：

```powershell
$env:PDD_ANTI_SERVICE_URL = "http://127.0.0.1:18089"
$env:PYTHONUTF8 = "1"
python -c "from pdd.anti_content import generate_anti_content as g; a=g(1797900336304); print(len(a.value), a.source, a.visit_time == '')"
```

如果服务端配置了令牌，同时设置：

```powershell
$env:PDD_ANTI_SERVICE_TOKEN = "和服务端相同的令牌"
```

预期输出类似：

```text
342 generator True
```

具体长度会随页面脚本和随机状态变化，不作固定值断言。`visit_time == ''` 表示新生成器不会携带旧 CDP 链路的 `x-visit-time` 请求头。

## 4. 服务接口约定

### `GET /health`

- 不需要令牌。
- 返回 `200` 和 `{"ok":true,"service":"pdd-anti-content"}`。

### `POST /generate`

请求头：

```text
Content-Type: application/json
X-Anti-Token: <仅服务端配置令牌时需要>
```

请求体：

```json
{}
```

或：

```json
{"server_time": 1797900336304}
```

字段说明：

- `server_time` 可省略；省略时由服务端向 `/api/server/_stm` 获取。
- 传值必须是正数毫秒时间戳。
- 服务不接收 Cookie，不保存请求内容，不生成图片上传签名。
- 每次成功请求都生成新的 `anti_content`，没有服务端结果缓存。

错误响应：

```json
{"ok":false,"error":"unauthorized"}
```

或 `not_found`、`invalid_json`、`invalid_server_time`、`generation_failed`。`generation_failed` 只在 HTTP 500 场景使用，详细堆栈看服务日志。

## 5. 当前拼多多业务和 anti-content 的关系

接入代码位置：

- `pdd/anti_content.py::generate_anti_content`：选择本地 worker 或远程 HTTP 服务。
- `pdd/client.py::ensure_anti`：所有拼多多调用统一生成并注入新的 anti-content；旧的 `cdp_url` 参数仅作签名兼容。
- `applications/pdd_publish/src/workflow.py::_with_anti`、`pdd/category.py`、`pdd/cli.py anti capture`：统一改用 `generate_anti_content`。
- `pdd/publish/upload_trace.py::_upload_stage`：在每张图片的 `get_signature` 前生成新 anti-content。

图片上传流程仍然是：

```text
每张图片
  → 获取一份新的 anti-content
  → get_signature
  → get_endpoint
  → store_image
```

不要改成整批共用一份 anti-content；历史实测整批共用会导致后续取签失败。模块级 worker/HTTP 服务只是复用运行容器，不复用生成结果。

## 6. 更新、重启和回滚

### 代码更新后

```bash
cd platforms/pdd/pdd-anti-content
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 pdd-anti-content
```

`up -d --build` 会重建镜像并替换容器；服务没有业务数据，替换过程不涉及数据迁移。应用侧修改了环境变量或代码后，重启实际运行任务/调度进程。

### 拼多多前端脚本更新后

如果 `commons.*.js` 或 `fbeZ` 模块发生变化：

1. 从当前页面脚本重新提取 `generator/vendor/fbeZ.factory.js`，更新 `generator/vendor/README.md` 里的来源哈希。
2. 运行 `npm test` 和（需要真实登录时）`npm run test:live`。
3. 执行 `docker compose up -d --build`，让容器加载新的 vendor 文件。
4. 用固定时间调用 `/generate` 两次，确认为非空且不同；再运行一次实际取签测试。

### 回滚

服务无常驻状态，回滚只需回到上一个已知可用的代码版本并重建：

```bash
# 示例：在仓库中检出上一个可用提交后
cd platforms/pdd/pdd-anti-content
docker compose up -d --build
```

若需要保留当前服务用于对比，先在 Compose 环境中改用一个不同的宿主机端口，例如 `PDD_ANTI_HTTP_PORT=18090`，再启动旧版本。

## 7. 常见问题

| 现象 | 排查 |
|---|---|
| `401 unauthorized` | 服务端设置了 `PDD_ANTI_SERVICE_TOKEN`，应用未设置或值不同；检查应用请求头 `X-Anti-Token` |
| `Connection refused` / 超时 | 服务未运行、宿主机端口不一致、绑定地址是 `127.0.0.1` 导致远程机器无法访问，或防火墙拦截 |
| `/health` 正常但 `/generate` 返回 500 | 查看 `docker compose logs`；通常是外部 `/api/server/_stm` 访问失败或 `fbeZ` 生成异常 |
| 生成成功但 `get_signature` 返回 `48143` | 确认每次请求都使用新 anti-content；确认站点前端脚本未变化；必要时重新提取 `fbeZ.factory.js`；不要把旧值缓存或整批复用 |
| `npm ci` 失败 | 构建机无法访问 npm 源；设置 `NPM_REGISTRY` 或配置可用的网络/代理 |
| 修改环境变量后没有生效 | 重启实际应用进程；检查变量是否写入该进程能读取的环境文件 |
| 应用仍启动本地 Node worker | 检查 `PDD_ANTI_SERVICE_URL` 是否为空；确认环境变量已加载到当前进程 |
| Docker 不可用 | 先安装 Docker Engine 和 Compose v2；仅需本机生成时可直接用进程内模式 |

## 8. 安全与边界

- 默认端口绑定 `127.0.0.1`，不要直接把服务端口暴露到公网。
- 跨主机/共享网络调用时建议设置 `PDD_ANTI_SERVICE_TOKEN`，并通过内网和防火墙限制来源。
- 服务只生成 anti-content，不保存 Cookie、账号、上传图片或商品数据。
- 服务发起的外部请求仅为生成器获取服务器时间；不会代替应用调用 `get_signature`、`store_image`。
- 不要把 `.env`、Cookie、真实令牌提交到 Git。需要保留的只是 `.env.example`。
