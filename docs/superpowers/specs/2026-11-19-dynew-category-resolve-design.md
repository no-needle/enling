# DY(新) 类目中文路径解析设计

日期：2026-11-19  
状态：设计已审阅待实现  
范围：仅 **DYNEW / DY(新)**；库方法 + CLI；不改 `verify dy-root`

## 目标

根据用户给出的**中文各级类目名称**，解析出词根接口所需的类目 ID：

- `cate_id`：叶子类目 ID
- `first_cate_id`：一级类目 ID
- 完整 `names` / `ids` 路径，便于核对与日志

成功标准：

- 输入 `["个人护理", "私处洗护", "安睡裤/安心裤"]` 或等价 `/` 路径字符串，得到  
  `cate_id=1000003548`、`first_cate_id=1000003462`（以线上搜索结果为准）。
- CLI `category resolve` 可独立调用；单测用 `responses` mock，不打外网。

## 非目标

- 旧 DY、TX 类目树
- 走树回退（`categoryFirstList` + `getCategoryById` 逐级下钻）
- 接入 `verify dy-root` 的中文路径参数（后续可做）
- 写飞书、绕过 `100013` / `9901`

## 方案（已选）

**按叶子名搜索，再校验整条路径名称序列。**

对齐前端 `CategoryCascader` / `common` 中的：

`GET /category/searchCategoryByCateName`  
参数：`cateName`（叶子或关键词）、`platform=DYNEW`、`isAuth=false`（查全库，不只账号已授权子集）

网关：`biplugs`（与 demand 相同 `plugs_base`）。

返回项中 `name` 常为 JSON 字符串，形如：

```json
[{"id":1000003462,"name":"个人护理"},{"id":1000003468,"name":"私处洗护"},{"id":1000003548,"name":"安睡裤/安心裤"}]
```

解析后与目标名称列表做**逐级精确相等**匹配；唯一命中则成功。

## 模块结构

```text
bianjie/category.py   # 解析、搜索封装、resolve、CategoryResolveError
bianjie/client.py     # Mixin 挂入 BianjieClient（与 DemandMixin 同模式）
bianjie/cli.py        # category resolve 子命令
tests/test_category.py
README.md             # 用法小节
```

| 单元 | 职责 |
|------|------|
| `parse_category_path` | 列表或 `/` 字符串 → 有序名称列表 |
| `search_category_by_name` | 薄封装搜索 API |
| `resolve_dynew_category` | 业务入口：规范化 → 搜叶子 → 路径过滤 → 结构化结果 |
| `CategoryResolveError` | not_found / ambiguous / invalid_input；与 `DemandApiError` 分离 |

## 输入规则

1. **列表**（推荐）：`["个人护理", "私处洗护", "安睡裤/安心裤"]`，无歧义。
2. **字符串**：先按 `/` 分段；用末段作 `cateName` 搜索；在候选路径中找名称序列完全相等者。
3. 若简单切开无命中，则尝试将相邻段用 `/` 拼回（处理叶子名自带 `/`），直至唯一命中或失败。
4. 空路径、空白段 → `invalid_input`。
5. 本阶段 `platform` 固定为 `DYNEW`（CLI 可暴露只读默认，不接其它平台）。

## 返回结构

成功时：

| 字段 | 含义 |
|------|------|
| `platform` | `"DYNEW"` |
| `names` | 各级中文名列表 |
| `ids` | 与 `names` 等长的 ID 列表（字符串） |
| `cate_id` | `ids[-1]`，叶子 |
| `first_cate_id` | `ids[0]`，一级 |
| `path_label` | `names` 用 ` > ` 拼接 |
| `is_leaf` | 搜索结果 `isLeaf == "Y"` 时为 true |

失败：

| 情况 | 行为 |
|------|------|
| 0 命中 | `CategoryResolveError`，reason=`not_found` |
| ≥2 条路径名完全相同 | reason=`ambiguous`，附候选摘要 |
| 非法输入 | reason=`invalid_input` |

## CLI

```bash
python -m bianjie category resolve --path "个人护理/私处洗护/安睡裤/安心裤"
python -m bianjie category resolve --name 个人护理 --name 私处洗护 --name "安睡裤/安心裤"
```

- 成功：JSON → stdout，退出码 0
- 失败：短错误 → stderr，退出码 1
- Session：与现有子命令相同（默认 `.bianjie_session.json`）

`--path` 与 `--name` 互斥；至少提供一种。

## 测试

`tests/test_category.py`（mock HTTP）：

- 列表与路径字符串解析到同一 `cate_id` / `first_cate_id`
- 叶子名称含 `/` 时字符串路径仍能对齐
- `not_found` / `ambiguous` / 空输入

不强制本阶段做真网联调（账号可能 `100013`）；联调作手工验收即可。

## 错误与风控

- 搜索接口业务码非 0：按现有 client/demand 习惯抛错或包装为 `CategoryResolveError`，不重试硬刚。
- `100013` 等市场权限码：解析类目本身通常仍可用（搜索在 plugs）；与词根拉取权限分开看待。
- 遵守 `min_plugs_interval_ms`；本 resolve 默认一次搜索请求。

## 实现顺序（概要）

1. 纯函数：路径规范化 + 候选匹配（可单测）
2. Mixin / client 挂载 + mock 搜索
3. CLI + README
4. 手工：`category resolve` 打真实 Session（权限允许时）
