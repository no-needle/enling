# 抖音词根单条验证 + 飞书多维表公共库设计

日期：2026-11-19  
状态：已实现（2026-11-19，单条验证 + feishu 备用库）  
来源影刀应用：运营-全配置-抖音-词根采集（`xbot_robot`）

## 目标

1. 把影刀「抖音渠道词根/关键词采集」的**核心数据获取**迁到本仓库，改为**纯接口**（`bianjie` 已有 demand API）。
2. **本阶段不做全量循环、不写飞书**：用手动配置跑通**单个类目**的词根归类 + 关键词拉取验证。
3. 落地可复用的 **飞书多维表标准库**（企业自建应用 `tenant_access_token`），供本仓库其它业务共用；词根任务后续再接入写表。

成功标准：

- 手动指定一个 DY 类目与一种需求类型后，能输出解密后的词根列表 + 对应关键词列表（stdout 和/或本地 JSON）。
- `feishu` 包可用 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` 获取 token，并对给定 `app_token`+`table_id` 执行 `list_records`（有权限时）。
- 不实现「待采集类目全量循环」「先删后写飞书」「双向关联写回」。

## 非目标（本阶段）

- 浏览器 RPA / 影刀运行时依赖
- 全类目、全需求类型循环采集
- 写入飞书词根表 / 关键词表 / 渠道类目状态
- 词根↔关键词双向关联回写
- 企微/飞书群异常通知

## 背景（影刀链路摘要）

原流程：配置环境（飞书筛抖音待采类目）→ 浏览器登录边界 BI → 产品研发页 DY → 按类目与需求类型采词根/关键词 → 飞书先删后写 → 双向关联。

本阶段用接口替代「登录后页面采集」中与词根/关键词相关的部分；类目与需求类型改为手动配置。

飞书多维表（后续写表时用，本阶段仅作公共库验证）：

- app_token：`KSnEbQ4cZaovTUsTIdocLYqhnJc`
- 词根表 / 关键词表 / 渠道类目：见影刀 README（本阶段不写）

## 仓库结构

```text
feishu/                 # 公共飞书多维表（各项目可 import）
  __init__.py
  auth.py               # tenant_access_token
  bitable.py            # 多维表 CRUD
bianjie/                # 边界BI（保持现有包）
  ...                   # client / demand / cli 等
  # CLI 增加 verify 子命令，或 jobs/ 薄封装
docs/superpowers/specs/
  2026-11-19-dy-root-verify-and-feishu-design.md
.env.example            # + FEISHU_* ；+ 单条验证手动项说明
```

不把 `bianjie` 迁到 `projects/`（已选布局 B）。

## 飞书公共库

### 鉴权

- 环境变量：`FEISHU_APP_ID`、`FEISHU_APP_SECRET`
- `get_tenant_access_token()`：请求开放平台，内存缓存过期前复用
- 可选：`FEISHU_BASE_URL`（默认 `https://open.feishu.cn`）

### 多维表方法（标准）

| 方法 | 对应开放接口能力 |
|------|------------------|
| `list_records(app_token, table_id, *, page_size, page_token, filter, ...)` | 分页查询记录 |
| `batch_create_records(app_token, table_id, records)` | 批量新增 |
| `batch_update_records(app_token, table_id, records)` | 批量更新 |
| `batch_delete_records(app_token, table_id, record_ids)` | 批量删除 |

约定：

- 统一抛 `FeishuApiError`（code/msg/body）
- 讲解型中文注释（对齐 AGENTS.md）
- 本阶段业务代码**不调用**写接口；可提供 `python -m feishu` 或文档示例做 `list_records` 自检

凭据不进仓库；`.env.example` 只留空键。

## 单条验证（边界 BI）

### 手动配置项

| 项 | 说明 |
|----|------|
| `platform` | 固定/默认 `DY` |
| `cate_id` | 叶子类目 ID |
| `first_cate_id` | 类目路径第一段（归类接口必填） |
| `date` / `dates_type` | 与 demand 约定一致（如 week + YYYYMMDD） |
| `demand_type` | 需求类型名称，如「定制需求」 |
| `use_gpt` / `use_ai` | 默认 0 / false，可配 |
| Session | 复用 `.bianjie_session.json`（先 `python -m bianjie login`） |

可通过 CLI 参数和/或 `.env` 中 `BIANJIE_VERIFY_*` 提供。

### 流程

1. `load_session`（必要时提示先 login）
2. `root_key_list_by_dy`（或 `root_key_list_auto(platform=DY)`）
3. 解密结果中本地筛选：按词根上的需求/demand 字段匹配 `demand_type`（映射规则实现时对照实际 JSON；若字段为 id，则维护「名称→id」表或允许直接传 id）
4. 取筛选后的 `rootWord` 列表（单条验证可限制最多 N 个词根，默认例如 5，避免一次打爆）
5. `get_dy_keyword_by_root`（`rootWordList` 为数组，JSON POST）
6. 打印 JSON；可选 `--out path.json` 落盘
7. **不写飞书**

### 需求类型（选项 C）

- 接口若不能按需求类型过滤：全量拉词根 → 本地筛 → 再打关键词
- 若解密结构与预期不符：验证 CLI 打印原始词根样例字段，便于补映射（不阻塞骨架）

## 错误与风控

- 沿用 `bianjie`：`DemandApiError`、`min_plugs_interval_ms`、Session 复用
- `100013` 等权限码原样失败，不重试硬刚
- 飞书权限不足时 `FeishuApiError`，与 BI 错误分离

## 测试

- `feishu`：mock token + `list_records` / batch 请求形状（不强制外网）
- `bianjie` 验证逻辑：mock plugs 的 root + keyword，断言本地筛选与调用参数
- 不强制真实账号 E2E（账号可能无市场权限）

## 实现顺序

1. `feishu` 鉴权 + bitable CRUD + 单测 + `.env.example`
2. 单条验证 CLI/作业：手动配置 → root → 本地筛 → keyword → 输出
3. README / AGENTS：多项目约定、`feishu` 用法、验证命令示例

## 后续（不在本 spec）

- 从飞书读「待采集渠道类目」驱动循环
- 先删后写词根/关键词表、回写采集状态
- A4 双向关联
