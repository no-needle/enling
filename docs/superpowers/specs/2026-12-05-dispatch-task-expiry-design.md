# 调度任务过期时间设计

日期：2026-12-05  
状态：已通过（用户确认「通过」）  
依据聊天确认：过期 → 标失败（同取消语义，`error=expired`）；覆盖排队/计划/暂停/**执行中**；次日 0 点用 Asia/Shanghai；方案 A 单列 `expires_at`；§1–§3 均 OK。

## 目标

1. 创建调度任务时可设置**过期时间**；到期后未终态任务自动失效。  
2. 支持：具体时长、指定时刻、快捷「第二天 0 点」「永不过期」。  
3. **未设置 = 永不过期**（`expires_at IS NULL`）。

## 非目标

- 渠道旧商品队列 `/tasks` 过期  
- cron「每一跳」单独过期（仍一行任务共用一个 `expires_at`）  
- 新增独立状态「已过期」（复用失败 + `error=expired`，与手动 `cancelled` 区分）  
- 改动租约 `leased_until` 语义（仍只服务执行中回收）

## 背景

- 现有：`schedule_type` / `next_run_at`（何时可领）、`leased_until`（执行中租约）。  
- `cancel_dispatch`：计划中/排队中/执行中/已暂停 → `status=失败`，`error=cancelled`，清租约；执行中则 `finish_interrupted(..., "已取消")`。  
- 管理端创建表单在 `DispatchView.vue`。

## 决策记录

| 项 | 选择 |
|----|------|
| 落库 | 单列 `expires_at`（ISO UTC 文本），NULL=永不过期 |
| 过期结果 | `失败` + `error=expired` |
| 作用状态 | 与 `cancel_dispatch` 一致（含执行中） |
| 次日 0 点 | Asia/Shanghai 日历次日 00:00 → 存 UTC |
| 默认 | 永不过期 |

## 数据模型

`dispatch_tasks` 增加：

```text
expires_at TEXT NULL  -- ISO UTC；NULL=永不过期
```

迁移：`ALTER TABLE` 追加列（旧任务保持 NULL）。

公开任务 JSON 增加 `expires_at`（空字符串或 `null` 表示永不过期，与现有字段风格一致即可）。

## 创建入参解析

`AdminCreateDispatch` / `create_dispatch_task` 增加可选字段（优先级建议：**显式 `expires_at` > `expire_in_sec` > `expire_preset`**；都缺省 → NULL）：

| 字段 | 含义 |
|------|------|
| `expire_preset` | `never`（默认）\| `next_midnight` |
| `expire_in_sec` | 相对现在的秒数（>0） |
| `expires_at` | 绝对 ISO 时间 |

解析放在小函数（如 `schedule_util.resolve_expires_at`），便于单测：

- `never` / 空 → `None`  
- `next_midnight` → 上海「今天+1 日 00:00」转 UTC ISO  
- `expire_in_sec=N` → `utc_now() + N`  
- 直接 `expires_at` → 规范化 ISO；若已过期可拒绝创建或允许（建议**拒绝创建**，避免立刻被扫掉难排查）

复制旧队列任务、飞书准备下游创建：默认不设过期（永不过期），除非调用方显式传入。

## 扫过期

`expire_due_dispatch(conn) -> int`：

```text
UPDATE … SET status=失败, error='expired', consumer='', leased_until=NULL, updated_at=now
WHERE expires_at IS NOT NULL AND expires_at <= now
  AND status IN (计划中, 排队中, 执行中, 已暂停[, 与 cancel 对齐的其它未终态])
```

对原 `执行中` 的行调用 `finish_interrupted(..., "已过期")`（可先查出再更新，或更新后按 task_id 补日志）。

挂载点：

1. `maintenance_dispatch`（后台 tick）  
2. `take_dispatch_task` 事务开头（与 reclaim/promote 并列，避免领到已过期）

返回值可并入 maintenance 摘要：`{"reclaimed", "promoted", "expired"}`。

## 管理端

创建对话框「过期时间」：

- 快捷：`永不过期`（默认）| `第二天 0 点` | `自定义时长` | `指定时刻`  
- 自定义时长：数值 + 单位（分/时/天）→ `expire_in_sec`  
- 指定时刻：`el-date-picker` → `expires_at`  
- 列表可选列展示过期时间（空显示「永不过期」）

## 单测

| 用例 | 期望 |
|------|------|
| 默认 / never | `expires_at` 空 |
| next_midnight | 落在上海次日 0 点对应 UTC |
| expire_in_sec | now+N |
| 扫过期 | 到期任务 → 失败 + expired |
| take 前过期 | 不会领到已到期单 |

## 验收

1. 相关单测通过。  
2. 管理端可创建四种过期设置；缺省永不过期。  
3. 到期后排队/计划/暂停/执行中变为失败且 `error=expired`。

## 边界

- 与租约回收独立：租约到期是回收再排队；任务过期是终态取消。  
- 成功/已跳过/已失败不再改写。  
- 不改 `common/` 公共包签名。  
