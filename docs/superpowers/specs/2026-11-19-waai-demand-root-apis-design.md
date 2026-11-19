# 词根需求归类 / 词根分析 API 客户端设计

日期：2026-11-19  
状态：已实现（2026-11-19）

## 目标

在现有 边界BI 登录客户端上，把产品需求分析页
（`/workTable/productDevelopment`）中「词根需求归类」「词根分析」相关接口
落成可调用的 Python 方法，并提供 CLI。

成功标准：

1. 加载已有 Session 后，可调用 `root_key_list` 等业务方法
2. 请求打到 `biplugs` 网关；登录仍走原有 `biprodapi`
3. 成功响应中的 AES 密文 `data` 自动解密为明文结构
4. `python -m bianjie demand ...` 能带参数调用并打印解密后的 JSON

## 非目标

- 不实现类目树选择 UI / 完整页面流程自动化
- 不绕过账号市场数据权限（`100013` 等业务码原样返回/抛出）
- 不把 Session、token、真实 cateId 提交进仓库

## 背景（探查结论摘要）

| 项 | 结论 |
|----|------|
| 网关 | `https://biplugs.ecbis.cn/prod`（`biprodapi` 上同 path 为 404） |
| 鉴权 | 与登录相同的 Cookie（`BI-token` 等）；`.ecbis.cn` 域可共用 |
| GET | Query；数组序列化对齐前端 `qs.stringify({indices:false})` |
| POST 业务 | `Content-Type: application/json`（form 会 400） |
| 响应 | 多数 `data` 为 AES-ECB 密文，前端 `decryptByAES` |

## 技术选型

- 沿用 `requests` Session、`cryptography`
- 新增 `decrypt_by_aes`（与现有 `encrypt_password` 同密钥/模式）
- 业务方法挂在 `BianjieClient` 上，另增 `plugs_base`；可选薄封装模块 `bianjie/demand.py` 只放路径常量与参数拼装，避免 `client.py` 无限膨胀

## 目录变更

```text
bianjie/
  crypto.py      # + decrypt_by_aes
  client.py      # + plugs_base；委托 demand 方法
  demand.py      # 新增：词根相关 API 封装
  cli.py         # + demand 子命令
tests/
  test_crypto.py # + 解密往返
  test_demand.py # mock biplugs
docs/superpowers/specs/
  2026-11-19-waai-demand-root-apis-design.md
```

## 双网关

- `api_base`（默认 `https://biprodapi.ecbis.cn/prod`）：登录、通用 `get`/`post`
- `plugs_base`（默认 `https://biplugs.ecbis.cn/prod`）：demand 词根方法内部使用
- 同一 `Session` / Cookie；`save_session` / `load_session` 可额外持久化 `plugs_base`
- 环境变量：`BIANJIE_PLUGS_BASE`（可选覆盖）

## 模块职责

### `crypto.decrypt_by_aes(cipher_b64: str) -> str`

- AES-128-ECB + PKCS7，密钥 `xishuiwangluoMDF`
- 输入 Base64 密文，输出 UTF-8 明文（通常再 `json.loads`）
- 与前端 `decryptByAES` 对齐；非 Base64/解密失败抛明确异常

### `bianjie/demand.py` + `BianjieClient` 方法

统一行为：

1. 用 `plugs_base` 发请求
2. 解析 JSON；若 `code` 属于鉴权失效集合，行为与现有客户端一致（可配合 `request_with_relogin`）
3. 若 `success`/`code==0` 且 `data` 为密文字符串 → 解密；能 `json.loads` 则返回对象，否则返回字符串
4. 业务失败（如 `100013`）抛 `DemandApiError`（含 code/content/trace/body），便于 CLI 与脚本区分

对外方法（TX/DY 成对；`platform` 由调用方传入或按方法固定）：

| 方法 | HTTP | Path |
|------|------|------|
| `root_key_list` | GET | `/demand/rootKeyList` |
| `root_key_list_by_dy` | GET | `/demand/rootKeyListByDy` |
| `get_keyword_by_root` | POST JSON | `/demand/getKeyWordByRoot` |
| `get_dy_keyword_by_root` | POST JSON | `/demand/getDyKeyWordByRoot` |
| `get_goods_info_by_root` | GET | `/demand/getGoodsInfoByRoot` |
| `get_dy_goods_info_by_dy_root` | GET | `/demand/getDyGoodsInfoByDyRoot` |
| `get_goods_info_by_keyword` | GET | `/demand/getGoodsInfoByKeyWord` |
| `get_dy_goods_list_by_keyword` | POST JSON | `/demand/getDyGoodsListByKeyWord` |
| `get_pin_picture` | POST JSON | `/demand/getPinPicture` |

关键入参约定（与前端一致，方法内可做轻量规范化，但不擅自改算法）：

- 归类：`platform, cateId, date, datesType, useGpt, firstCateId`；可选 `shopPlatform/shopId/jsonUrl`
- 关键词：`rootWordList` 为 **list[str]**；`useAi` 为 bool；POST JSON
- 商品 by root / TX by keyword：`month` 为 `YYYY-MM`；`rootWordList` 为 **逗号字符串**（list 入参时内部 `join(",")`）
- DY by keyword：`startDate/endDate/daysType/keyWord`；建议带 `platform=DY`

另提供可选便捷方法 `root_key_list_auto(platform=...)`：按 `TX`/`DY` 选 path，减少 CLI 分支。

### CLI `demand`

子命令示例：

```text
python -m bianjie demand root-list --platform TX --cate-id ... --date 202410 --dates-type month --use-gpt 0 --first-cate-id ...
python -m bianjie demand keywords --platform TX --cate-id ... --date 202410 --dates-type month --root 词1 --root 词2
python -m bianjie demand goods-by-root --platform TX --cate-id ... --month 2024-10 --dates-type month --root 词1
python -m bianjie demand goods-by-keyword ...
python -m bianjie demand pin --keyword ... [--page-now 1] [--page-size 100]
```

- 默认 `load_session`；支持现有自动重登环境变量流程（与 `get`/`post` 一致）
- stdout 打印解密后的 JSON；错误走 stderr + 非 0 退出码
- token 仍脱敏，不打印完整 JWT

## 错误处理

| 情况 | 行为 |
|------|------|
| HTTP 非 2xx | `raise_for_status` |
| 鉴权码 `-1/-7/9901` | 与现有一致；CLI 可重登一次 |
| 业务码非 0（含 `100013`） | `DemandApiError` |
| 密文解密失败 | 明确异常，附带原始 `data` 前缀脱敏 |

## 测试

- `decrypt_by_aes`：与 `encrypt_password` 往返；已知向量可选
- demand 方法：`responses` mock `biplugs` URL；断言 method、JSON Content-Type、query/body 字段、解密结果
- 不强制打真实外网（账号可能无市场数据权限）

## README / AGENTS

- 补充 `plugs_base`、demand 方法列表与 CLI 示例
- 标准库/第三方说明：无新第三方依赖；`json` 用于解密后解析

## 实现顺序（计划阶段细化）

1. `decrypt_by_aes` + 单测  
2. `DemandApiError` + `demand.py` 核心请求/解密  
3. 挂到 `BianjieClient`（`plugs_base`）  
4. CLI `demand`  
5. README / `.env.example`（`BIANJIE_PLUGS_BASE`）
