-- 在选定的采集库内执行。范围字段区分大小写，业务日期采用来源报表的日期。
-- 每个平台的数据类型按版本登记一份 JSON Schema，保留历史定义供旧快照解析。
CREATE TABLE IF NOT EXISTS collect_schemas (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  platform VARCHAR(64) NOT NULL,
  data_type VARCHAR(64) NOT NULL,
  schema_version INT UNSIGNED NOT NULL,
  description VARCHAR(255) NOT NULL,
  schema_json JSON NOT NULL,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  UNIQUE KEY by_version(platform,data_type,schema_version),
  CHECK (schema_version > 0),
  CHECK (JSON_TYPE(schema_json)='OBJECT' AND JSON_CONTAINS_PATH(schema_json,'one','$.type')=1
         AND JSON_UNQUOTE(JSON_EXTRACT(schema_json,'$.type')) IN ('object','array'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS collect_batches (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  batch_id CHAR(32) NOT NULL UNIQUE,
  workflow_id VARCHAR(128), root_task_id VARCHAR(128), run_id VARCHAR(128),
  job_name VARCHAR(128) NOT NULL,
  platform VARCHAR(64) NOT NULL, data_type VARCHAR(64) NOT NULL,
  scope_key VARCHAR(191) NOT NULL, shop_key VARCHAR(191), account_id VARCHAR(128),
  start_date DATE NOT NULL, end_date DATE NOT NULL,
  collect_mode VARCHAR(20) NOT NULL DEFAULT 'snapshot',
  params JSON, expected_count BIGINT UNSIGNED,
  actual_count BIGINT UNSIGNED NOT NULL DEFAULT 0,
  total_parts BIGINT UNSIGNED, success_parts BIGINT UNSIGNED NOT NULL DEFAULT 0,
  failed_parts BIGINT UNSIGNED NOT NULL DEFAULT 0,
  status VARCHAR(16) NOT NULL DEFAULT 'running', error_message TEXT,
  created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3),
  started_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3), finished_at DATETIME(3),
  INDEX by_scope(platform,data_type,scope_key,collect_mode,status,id),
  INDEX by_task(root_task_id,run_id), INDEX by_workflow(workflow_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 同一批次可按日期、页码或对象拆分。重试沿用分片键，不能用临时任务编号代替。
CREATE TABLE IF NOT EXISTS collect_parts (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  batch_id CHAR(32) NOT NULL, part_key VARCHAR(255) NOT NULL,
  part_type VARCHAR(32) NOT NULL, part_params JSON,
  task_id VARCHAR(128), run_id VARCHAR(128), device_id VARCHAR(128),
  record_count BIGINT UNSIGNED NOT NULL DEFAULT 0, retry_count INT UNSIGNED DEFAULT 0,
  status VARCHAR(16) NOT NULL, error_message TEXT,
  started_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3), finished_at DATETIME(3),
  UNIQUE KEY by_part(batch_id,part_key), INDEX by_task(task_id),
  FOREIGN KEY (batch_id) REFERENCES collect_batches(batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 业务键确定记录身份，内容摘要用于比较版本。只在同批内去重，保留跨批历史。
CREATE TABLE IF NOT EXISTS collect_data (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  platform VARCHAR(64) NOT NULL, data_type VARCHAR(64) NOT NULL,
  scope_key VARCHAR(191) NOT NULL, shop_key VARCHAR(191), account_id VARCHAR(128),
  business_date DATE NOT NULL, business_key JSON NOT NULL, business_key_hash BINARY(32) NOT NULL,
  batch_id CHAR(32) NOT NULL, part_id BIGINT UNSIGNED NOT NULL, task_id VARCHAR(128),
  data JSON NOT NULL, data_hash BINARY(32) NOT NULL, schema_version INT UNSIGNED NOT NULL DEFAULT 1,
  source_updated_at DATETIME(3), collected_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3),
  created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3),
  UNIQUE KEY by_record(batch_id,business_key_hash),
  INDEX by_date(platform,data_type,scope_key,business_date,batch_id),
  INDEX by_history(business_key_hash,id),
  FOREIGN KEY (part_id) REFERENCES collect_parts(id),
  FOREIGN KEY (batch_id) REFERENCES collect_batches(batch_id),
  CHECK (JSON_TYPE(data) IN ('OBJECT','ARRAY'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 写外部系统前先占位。跨批同一目标业务键共用一行，超时结果未知时先回查。
CREATE TABLE IF NOT EXISTS collect_sync_records (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  data_id BIGINT UNSIGNED, batch_id CHAR(32),
  target_type VARCHAR(32) NOT NULL, target_key VARCHAR(191) NOT NULL,
  business_key_hash BINARY(32) NOT NULL, data_hash BINARY(32),
  target_record_id VARCHAR(191), task_id VARCHAR(128),
  status VARCHAR(16) NOT NULL, retry_count INT UNSIGNED DEFAULT 0, error_message TEXT,
  synced_at DATETIME(3), created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3),
  updated_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  UNIQUE KEY by_target(target_type,target_key,business_key_hash),
  INDEX by_batch(batch_id,status), INDEX by_data(data_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 先按日期选最新完整批次。即使新批次没有明细，也能覆盖此前同日的非空结果。
CREATE OR REPLACE VIEW collect_latest AS
SELECT d.* FROM collect_data d
JOIN collect_batches b ON b.batch_id=d.batch_id
WHERE b.status='complete' AND b.collect_mode='snapshot'
  AND d.business_date BETWEEN b.start_date AND b.end_date
  AND NOT EXISTS (
    SELECT 1 FROM collect_batches n
    WHERE n.platform=b.platform AND n.data_type=b.data_type AND n.scope_key=b.scope_key
      AND n.collect_mode='snapshot' AND n.status='complete' AND n.id>b.id
      AND d.business_date BETWEEN n.start_date AND n.end_date
  );
