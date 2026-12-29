# bianjie_goods_overview

## 输入与输出

- 应用标识为 `bianjie_goods_overview`。
- **输入**　采集可传 `business_date`，默认北京时间昨天。可指定 `account_name`、`batch_id`。利润同步用 `operation=sync_bi_profit` 和业务日期。
- **输出**　先检查 `ok`。采集返回 `batch_id`、`business_date`、`scope_key`、`count`、`expected_count`、`total_parts`。同步返回 `source_batch_id`、`rows`、`target_table_id`。
- **交接与写入**　采集导出并核对后入库。利润同步读取完整快照再写入飞书，支持独立重试。

进入解压后的 bianjie_goods_overview 目录，使用 Python 3.15 创建并激活独立虚拟环境。运行库 wheel 在 vendor 中，第三方依赖从 pip 源安装。

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python -m taskhub_sdk build app.json
```

开发时在 main.py 的 run(payload) 处设断点，从 tests 运行离线用例。本应用只读取同目录的 .env。请按 .env.example 填写实际运行所需的配置，避免提交凭据。

在 Worker 上用 python -m taskhub_sdk install dist/bianjie_goods_overview-1.7.4.zip 安装。修改业务源码后同步升级 app.json 和 pyproject.toml 中的应用版本。

## 调试当前源码

在解压并安装的工程目录执行 `python -m taskhub_sdk debug task.local.json`。文件包含 job（填写 `bianjie_goods_overview`）与 payload。此命令会真实调用当前源码，不会切到 Worker 安装的版本。仅需离线验证时使用上面的 unittest 命令。

src/parser.py 解析报表，src/schema.py 定义字段，src/repository.py 调用统一采集仓储。

## 账号与利润同步

商品总览优先复用本机会话，缺少会话或明确过期时使用任务绑定的可用账号。多账号要指定 account_name。不同账号请隔离会话文件。采集返回 data_date、collected_at 和 collected_at_ms，分别对应业务日期和实际采集时间。

同步利润应在边界商品总览和相关拼多多稳定成本采集全部完成后，独立调度一次本应用。普通采集不会直接写入飞书。任务示例如下。

```json
{
  "job": "bianjie_goods_overview",
  "payload": {
    "operation": "sync_bi_profit",
    "business_date": "2026-12-27"
  }
}
```

将示例日期改为目标业务日。同步读取该业务日最新完整快照，未指定日期时使用北京时间昨日。需配置采集库 MYSQL_COLLECTION_DATABASE、飞书 FEISHU_APP_ID 和 FEISHU_APP_SECRET，另在 本应用的 .env 设置 BIANJIE_PROFIT_APP_TOKEN、BIANJIE_PROFIT_CONFIG_TABLE、BIANJIE_PROFIT_TARGET_TABLE。请先在隔离测试表验证字段与权限。

默认不允许清理目标表旧行。存在待清理行时会在写入前停止，只有企业确认允许按日替换后才可在设备设置 BIANJIE_PROFIT_ALLOW_DELETE=1。响应丢失时先核对目标记录和 collect_sync_records，重试同一日期的同步任务，不必重复导出。
