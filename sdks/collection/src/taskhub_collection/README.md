# 统一采集库

建议在现有 MySQL 实例新建 taskhub_data，使用 MySQL 8.0.16 及以上，在目标库执行 [schema.sql](sql/schema.sql)。建表账号需要建表、外键和视图相关权限。运行账号只需对应表读写及视图查询权限。部署前确认数据库名，脚本不自动建库或删除旧表。

## 升级前检查

写入前按平台、数据类型和版本检查 collect_schemas，并校验 JSON 根类型。快手视频需先执行 [来源登记脚本](sql/kwai_video_v1.sql)。字段级校验仍由各来源负责。升级时应先排空旧版采集任务，同批次不要混跑新旧写入器。

分片计划参数使用 JSON 对象，保留键 `_enling_receipt` 由仓储写入日期和版本。重试时允许行顺序变化，业务键或内容不同会报错。无回执的历史非空分片用已有明细摘要校验，历史空分片无法确认日期和版本时请重新创建批次。

## 如何存一条结果

- collect_batches 代表一轮采集。platform、data_type、scope_key 共同定义一个独立数据范围。快手合作视频用店铺编号作为 scope_key。BI 报表可用租户和项目的稳定组合。不同过滤条件的局部报表要分开，避免互相覆盖。
- collect_parts 保存分片回执。part_key 在同批内唯一，例如日期加页码、对象 ID。重试沿用原键。首页本身有数据也算一片。
- collect_data 每行保存一条逻辑记录，data 可以是对象或数组。分页接口返回的多条视频逐条写入，单条视频内部的指标数组可直接保留。业务编号用字符串。business_key 存稳定标识，快手用视频 ID 和商品 ID。business_key_hash 还需包含平台、数据类型、范围和业务日期。data_hash 只比较内容，不参与身份判断。
- collect_sync_records 记录外部写入。按目标类型、目标编号和业务键去重，目标编号应区分不同表。发送前先占位并提交，超时后先查目标记录，确认已存在就更新，禁止直接重复新增。
- params、part_params 只存允许的筛选字段。不要保存整份任务参数、登录态或授权信息。account_id 只存内部编号。

## 读取

```sql
SELECT business_date, business_key, data
FROM collect_latest
WHERE platform='kwaixiaodian' AND data_type='video'
  AND scope_key='示例店铺' AND business_date='2026-12-01';
```

快照模式要求完整覆盖起止日期内的每一天。分片和数据同事务入库，全部成功且实收条数匹配才标记 complete。视图按批次创建顺序选取，晚完成的旧批次不会覆盖新批次。空批次也参与覆盖。增量数据用 incremental 单独保存，不进入快照视图。历史批次通过 collect_data.batch_id 查询。

切换前排空旧任务，备份快手旧表，按需要补采历史日期，保留旧飞书新增回执以防重复。不要只迁移有数据的日期，空批次也有业务含义。

## 快手切换步骤

1. 暂停新一轮采集，等待旧分页和飞书任务结束。在原 MySQL 实例创建 taskhub_data 并执行本目录的 sql/schema.sql。原库如果有 kwai_feishu_creates，运行账号需保留该表 SELECT、INSERT 权限，新旧库在同一事务写入新增占位。
2. 在所有执行快手采集、分页、视频同步、交付核验的 Worker 根目录 .env 增加下列配置，保留原 MYSQL_DATABASE 和连接凭据，然后重启这些 Worker。

   ```dotenv
   MYSQL_COLLECTION_DATABASE=taskhub_data
   ```

3. 先采集一个店铺一天的数据，检查 collect_batches 中 status 为 complete、actual_count 等于 expected_count、success_parts 等于 total_parts。飞书任务先用 dry_run=true 核对新增和更新数量。交付核验依赖历史视频，补采所需日期后再恢复定时任务。
4. 未配置或留空时继续使用旧库。切换后不会自动复制历史快照，也不会在新库故障时改读旧表。回退前同样先排空任务，所有相关 Worker 同时移除该变量并重启。

## 其他平台接入

先向 collect_batches 插入 running 批次，在 total_parts 为空时可以动态登记分片。预先确定了分片的流程，需先写入 total_parts、expected_count 和所有 pending 的 collect_parts。每片在一个独立事务中调用下列方法，失败回滚。预登记模式在最后一片校验总数并完成，动态模式由业务入口核对全部分片和条数后完成，快手示例见 _plan_pages。

```python
from taskhub_collection.repository import save_records, read_latest

save_records(cur, batch_id, "page:1", [(["商品编号"], {"销量": 10})],
             platform="bi", data_type="sales", scope_key="示例项目", business_date="2026-12-01")
conn.commit()
rows = read_latest(cur, platform="bi", data_type="sales", scope_key="示例项目")
```

同批同分片重试直接返回首次成功条数。分页失败时保留 running 批次，查看 failed_parts 并重试原页。若来源总数已变化，重新采集整轮。飞书新增结果不明时保留 sending，下一次按业务键确认目标记录后补记 complete，未查到时拦截重复新增。

## 字段登记

执行 schema.sql 后，在同一库执行 [kwai_video_v1.sql](sql/kwai_video_v1.sql) 登记快手视频 v1。新来源每个版本登记一条 collect_schemas，按 platform、data_type、schema_version 关联 collect_data。schema_json 的 properties 说明字段，required 列出必须出现的键，数组用 items 描述元素。字段必须出现和允许空值分别定义。变更时新增版本，保留历史定义。当前登记表用于查询和核对，写入端不自动逐字段校验。

```sql
SELECT description, schema_json FROM collect_schemas
WHERE platform='kwaixiaodian' AND data_type='video' AND schema_version=1;
```
