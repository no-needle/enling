# bianjie — 边界 BI 客户端

模拟 `waai.ecbis.cn` 登录，复用 Cookie 调业务接口；词根/市场数据走 `biplugs`，登录走 `biprodapi`。

仓库根目录安装依赖并配置 `.env`（见根目录 `.env.example`）。更完整的项目说明见根 [`README.md`](../../README.md)；风控见 [`docs/风控说明.md`](../../docs/风控说明.md)。

## 生产运行

在独立 Windows Worker 的仓库根目录安装依赖，将边界 BI 配置写入 `bianjie/.env`。需要从 Chrome 采集设备或导入会话时，在 Worker 本机操作。Session、设备库和浏览器数据均保存在该 Worker。

Worker 经 TaskHub 生产 HTTPS 入口领取和回报任务。边界 BI 客户端直接调用平台 HTTP 接口，登录和词根查询使用平台会话。 [生产入口](https://taskhub.waai.space/) · [TaskHub Docker 部署手册](../../docs/TaskHub环境安装与部署.md#server)

## 环境变量（常用）

| 变量 | 作用 |
|------|------|
| `BIANJIE_USERNAME` / `BIANJIE_PASSWORD` | 登录账号；密码客户端 AES 后再提交 |
| `BIANJIE_DEVICE_ID` | 可选，显式指纹；不填则按电脑+浏览器从设备库解析/采集 |
| `BIANJIE_BROWSER` | 默认 `chrome`（本机 Chrome） |
| `BIANJIE_API_BASE` | 登录网关，默认 `https://biprodapi.ecbis.cn/prod` |
| `BIANJIE_PLUGS_BASE` | 词根网关，默认 `https://biplugs.ecbis.cn/prod` |
| `BIANJIE_MIN_PLUGS_INTERVAL_MS` | biplugs 最小间隔，默认 `1000`；`0` 关闭 |
| `BIANJIE_SESSION_FILE` | Session 路径，默认 `bianjie/.bianjie_session.json` |
| `BIANJIE_VERIFY_*` | `verify dy-root` 默认类目/日期/需求类型等 |

凭据与 Session、设备库勿提交仓库。

## 登录

```bash
# 在仓库根目录
python -m bianjie login
# 或
python -m bianjie
```

流程简述：

1. 解析 `deviceId`（环境变量 → 设备库 → 必要时自动打开 BI 采集）
2. `POST /auth/login`（表单 + AES 密码 + `access-referer`）
3. Cookie 写入 `bianjie/.bianjie_session.json`

后续 CLI 在 Session 过期（业务码 `-1` / `-7` / `9901`）且 `.env` 账号齐全时会自动重登再重试。

## 从浏览器导入 Session（推荐，避免挤掉网页登录）

边界 BI 单点登录：脚本再 `login` 容易把浏览器踢下线。测试采集请用浏览器已有 Cookie 写入 `bianjie/.bianjie_session.json`（**不会**随浏览器自动同步，需执行下面命令）。

### Cookie 头导入（日常桌面 Chrome）

新版 Chrome（如 157）对默认用户目录会忽略 `--remote-debugging-port`，`9222` 拒绝连接是正常的，请改用本方式：

1. 日常 Chrome 打开 `https://waai.ecbis.cn/?debug=off` 并保持登录  
2. F12 → Network → 任意 `ecbis.cn` 请求 → Request Headers → 复制 **Cookie** 整段真实值（需含 `BI-token`、`rsid`；勿用文档里的 `...` 占位符）  
3. 仓库根目录执行：

```bash
python -m bianjie session import-cookie --cookie "BI-token=这里粘贴完整值; rsid=这里粘贴完整值; ..."
python -m bianjie get /auth/info
```

导入成功后**不要再 login**，直接 `get` / `demand` / 测试脚本。

### CDP 导入（可选）

```bash
python -m bianjie session import-browser --cdp http://127.0.0.1:9222
```

仅当 Chrome 用**非默认** `--user-data-dir` 启动并带 `9222` 时可用；不是桌面日常窗口。通用能力见 [`common/browser/README.md`](../../common/browser/README.md)。

## deviceId

```bash
python -m bianjie device collect --browser chrome
python -m bianjie device import --value "<指纹>"
python -m bianjie device list
python -m bianjie device show
```

采集页默认带 `?debug=off`，避免站点反调试打断。设备库存 `bianjie/.bianjie_devices.json`（gitignore）。

## 通用请求

```bash
# 轻量校验登录是否有效：通常只有 verify + uid
python -m bianjie get /auth/info

# 用户资料：data.userInfo（公司名、昵称、手机等）+ token + hasRadix
# 注意：响应里的 JWT 勿整段贴到日志/仓库，需脱敏
python -m bianjie get /auth/getUserInfo

python -m bianjie post /some/api --json "{\"a\":1}"
```

## 词根 demand

登录仍用已有 Session；请求打 `BIANJIE_PLUGS_BASE`（默认 biplugs），成功时自动 AES 解密 `data` 后打印 JSON。  
这些命令对应产品需求分析页上的**单次接口调用**（一次请求拿回解密结果），不是浏览器翻页爬整站。无市场权限时常见业务码 `100013`（无法靠客户端绕过）。

前置：`python -m bianjie login`（或已有有效 `bianjie/.bianjie_session.json`）。  
公共参数含义：

| 参数 | 含义 |
|------|------|
| `--platform` | `TX`（淘系）或 `DY`（抖音）；CLI 会按平台选不同 path |
| `--cate-id` | 叶子类目 ID（前端 `cateId`） |
| `--first-cate-id` | 一级类目 ID（归类接口必填，前端 `firstCateId`） |
| `--date` / `--dates-type` | 统计周期：如 `month` + `202410`（YYYYMM），或 `week` + `20261106`（YYYYMMDD） |
| `--month` | 商品类 TX 接口用的月份，形如 `YYYY-MM` |
| `--root` / `--keyword` | 可重复传入多个词：`--root a --root b` |

### 1. `demand root-list` — 词根需求归类

拉取某类目在指定周期下的**词根列表**（及需求归类相关字段），对应：

- TX：`GET /demand/rootKeyList`
- DY：`GET /demand/rootKeyListByDy`

```bash
python -m bianjie demand root-list \
  --platform TX \
  --cate-id <叶子类目ID> \
  --first-cate-id <一级类目ID> \
  --date 202410 \
  --dates-type month \
  --use-gpt 0
```

- `--use-gpt`：是否走 GPT 归类，`0`/`1`，默认 `0`（与前端 `useGpt` 一致）
- 可选：`--shop-platform` / `--shop-id` / `--json-url`（店铺维度或本地 JSON 回放）
- DY 示例把 `--platform DY` 即可，其它字段同形；`week` 的 `date` 为**周一～周日**那周的**周日**（终点，对齐响应 `maxMonth`；如填 `20261108` → 数据约 `11-02`～`11-08`）。近两周锚点：`python scripts/week_anchor_sunday.py`（默认两周前的周日 YYYYMMDD）

### 2. `demand keywords` — 按词根拉关键词

给定一个或多个**词根**，拉关联关键词列表。对应：

- TX：`POST /demand/getKeyWordByRoot`（JSON body，`rootWordList` 为数组）
- DY：`POST /demand/getDyKeyWordByRoot`

```bash
python -m bianjie demand keywords \
  --platform TX \
  --cate-id <叶子类目ID> \
  --date 202410 \
  --dates-type month \
  --root 防晒
```

- `--root` 可多次：`--root 防晒 --root 保湿`
- 可选 `--use-ai`：打开 AI 相关开关（前端 `useAi`）
- 通常先 `root-list` 拿到词根，再对本命令传入关心的根词

### 3. `demand goods-by-root` — 按词根拉商品

按词根查商品侧数据。对应：

- TX：`GET /demand/getGoodsInfoByRoot`
- DY：`GET /demand/getDyGoodsInfoByDyRoot`

```bash
python -m bianjie demand goods-by-root \
  --platform TX \
  --cate-id <叶子类目ID> \
  --month 2024-10 \
  --dates-type month \
  --root 防晒
```

- `--month` 必须是 `YYYY-MM`（与归类用的 `YYYYMM` 日期格式不同）
- `--root` 可多次；客户端会拼成接口需要的逗号分隔字符串

### 4. `demand goods-by-keyword` — 按关键词拉商品

按**关键词**查商品。TX / DY 参数形态不同：

- TX：`GET /demand/getGoodsInfoByKeyWord`，要 `--month` + `--dates-type`
- DY：`POST /demand/getDyGoodsListByKeyWord`，要 `--start-date` + `--end-date` + `--days-type`（无 `--month`）

```bash
# 淘系
python -m bianjie demand goods-by-keyword \
  --platform TX \
  --cate-id <叶子类目ID> \
  --month 2024-10 \
  --dates-type month \
  --keyword 防晒霜

# 抖音（示例）
python -m bianjie demand goods-by-keyword \
  --platform DY \
  --cate-id <叶子类目ID> \
  --start-date 202410 \
  --end-date 202410 \
  --days-type month \
  --keyword 防晒霜
```

- `--keyword` 可多次
- DY 的起止日期格式对齐前端（常见为 `YYYYMM` / 周期对应值），与 `days-type` 一起表示统计窗口

### 5. `demand pin` — 拼图

按关键词拉拼图素材列表：`POST /demand/getPinPicture`。

```bash
python -m bianjie demand pin --keyword 防晒
```

- 可选：`--page-now`（默认 1）、`--page-size`（默认 100）
- 不依赖 `--cate-id` / 平台参数（与词根归类链路独立）

### 和 `verify dy-root` 的关系

`verify dy-root` 会编排：**DY 词根归类 → 按需求类型本地筛选 → 再对筛出的词根打 keywords**（一次验证链路）。  
上面的 `demand *` 则是拆开的原子接口，方便单独调试某一跳。

单类目归类冒烟（脚本内写死类目常量；默认 TX 安睡裤/安心裤。DY 若 `1000102`/`100013` 多为账号权限问题）：

```bash
python scripts/fetch_root_key_list.py
```

词根分析冒烟（归类取词根 → DY/TX 按词根拉关键词；默认对齐网页曾通的沐浴棉）：

```bash
python scripts/fetch_root_analysis.py
# 或拆开：
# python -m bianjie demand root-list --platform DY --cate-id ... --first-cate-id ... --date ... --dates-type week --use-gpt 0
# python -m bianjie demand keywords --platform DY --cate-id ... --date ... --dates-type week --root 词1 --root 词2
```

## 单条验证 verify

手动一个类目 + 一种需求类型：词根归类 → 本地筛需求类型 → 拉关键词（不写飞书、不做全量循环）。

```bash
python -m bianjie verify dy-root \
  --cate-id <叶子> --first-cate-id <一级> \
  --date 20261106 --dates-type week \
  --demand-type 品类需求 --max-roots 5 --out verify_out.json
```

## 代码调用

```python
from bianjie import BianjieClient

client = BianjieClient()
client.login(username, password, device_id)
client.save_session()

client2 = BianjieClient()
client2.load_session()
roots = client2.root_key_list(
    platform="TX",
    cate_id="...",
    date="202410",
    dates_type="month",
    use_gpt=0,
    first_cate_id="...",
)
```

公开符号见包 `__init__.py`：`BianjieClient`、`LoginError`、`SessionExpiredError`、`DemandApiError`、`ensure_device_id`、`resolve_device_id`。

## 模块

| 文件 | 作用 |
|------|------|
| `client.py` | Session 登录、GET/POST、`plugs_base`、过期重登 |
| `crypto.py` | AES 密码/解密、`access-referer`（RSA） |
| `demand.py` | 词根归类 / 关键词 / 商品 / 拼图 API |
| `verify.py` | DY 单类目验证编排 |
| `device_store.py` / `device_collect.py` | 设备库与浏览器采集 |
| `session_import.py` | 适配 `browser/` → `bianjie/.bianjie_session.json`（测试免 login） |
| `cli.py` / `__main__.py` | `python -m bianjie ...` |

## 依赖（本包相关）

| 库 | 用途 |
|----|------|
| `requests` | HTTP；`Session` 管 Cookie |
| `cryptography` | AES / RSA |
| `python-dotenv` | 加载 `.env`（CLI） |
| `playwright` | 可选，仅 `device collect` |
