# 拼多多每日飞书同步

## 输入与输出

- 应用标识为 `pdd_daily_feishu_sync`。
- **输入**　必传 `shop_id` 和 `run_date` 或 `business_date`。可传 `data_types` 单值或数组限定范围。
- **输出**　先检查 `ok`。`status`、`shop_id`、`business_date`、`tables`。失败看 `error_code` 和 `error`。
- **交接与写入**　从数据库读取对应范围的采集结果，同步飞书并保存写入回执。

从统一采集库读取已完成的日快照，按店铺、日期和数据类型同步。单独重试不会触发平台采集。公共连接和平台参数统一填写在本应用的 .env。

在开发包根目录执行 `python -m pip install -r requirements.txt`，再运行 `python -m unittest discover -s tests` 和 `python -m taskhub_sdk build app.json`。PyMySQL 用于采集库，requests 用于飞书，python-dotenv 负责配置加载。
