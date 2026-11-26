# 抖店上架防风控策略

日期：2026-11-25  
状态：已实现  
对照：用户确认「统一」方案（命中立即阻塞 + 单间 5–10 分钟随机间隔 + 提交前模拟人手旁路请求）

## 目标

在现有浏览器现签 + `addWithSchema` 路径上增加**运营侧保护**，降低连发加重店铺限制的概率；**不**宣称绕过平台「非官方发品」判定，也**不**改为开放平台 API（另开需求）。

## 行为

1. **风控识别**：`code=10013` 或文案含「非官方」「发品方式」「疑似」「非正规」等 → 标记 `risk_blocked`
2. **立即阻塞**：本单按失败 ack / 飞书「数据异常」；进程卡住等人输入 `continue`（可选飞书告警）后才继续取下一单；阻塞期间**不再提交**
3. **传图后等待**：全部图片上传成功后 `random.uniform(120, 240)` 秒再调 getSchema/addWithSchema
4. **单间间隔**：每单结束后再等 `120–240` 秒；下一单上传前随机打开 `/ffa/g/list` 或刚上架 `create?product_id=`
5. **模拟人手请求**（上架接口前）：`canCreateGood` → `list` → 可选 `getAvailableComponent`；失败仅 warn

## 配置

| 变量 / payload | 默认 | 含义 |
|----------------|------|------|
| `DOUDIAN_ANTI_RISK` / `anti_risk.enabled` | true | 总开关 |
| `DOUDIAN_PUBLISH_INTERVAL_MIN_SEC` | 300 | 单间最小间隔 |
| `DOUDIAN_PUBLISH_INTERVAL_MAX_SEC` | 600 | 单间最大间隔 |
| `DOUDIAN_ANTI_RISK_SIMULATE` | true | 提交前模拟旁路 |
| `DOUDIAN_ANTI_RISK_BLOCK` | true | 命中后阻塞等人 |

## 模块

- `doudian/publish/anti_risk.py`：检测、间隔、阻塞、模拟请求
- `pipeline.publish_product`：提交前调用模拟请求；报告带回 risk 标记
- `auto.run_auto_publish_loop`：间隔 + 命中阻塞

## 非目标

- 自动解除店铺 `10013` 处罚
- 伪造监控埋点糊弄平台
- 改走开放平台发品 API
