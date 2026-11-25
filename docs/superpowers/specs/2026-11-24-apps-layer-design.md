# apps 任务层设计

日期：2026-11-24  
状态：已落地（一期迁移 `doudian_publish`）

## 目标

把「可被调度的具体任务」从业务库包中拆到 `apps/`，兼容后期 24h `scheduler`：

```text
队列消息 {job, payload} → apps.run_job(job, payload) → 库包 API
```

## 分层

| 层 | 目录 | 职责 |
|----|------|------|
| 业务库 | `doudian/` 等 | 渠道协议与编排函数 |
| 公共 | `common.feishu` / `browser` / `db` / `taskhub` | 可复用能力 |
| 任务 | `apps/` | `JOB_NAME` + `run(payload)` + 注册表 |
| 调度 | `scheduler/`（后期） | 常驻消费 → `run_job` |

## 约定

- 每个任务：`register(JOB_NAME, run)`
- `run` 返回可 JSON 序列化的 dict，含 `ok: bool`
- CLI：`python -m apps.doudian_publish` 或 `python -m apps run doudian_publish`

## 已迁移

- `doudian publish-auto` → 转调 `apps.doudian_publish`
- 库函数 `doudian.publish.auto.*` 保留，供 apps 与单测使用
