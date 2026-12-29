-- 旧表没有店铺标识，不能安全推断历史行归属。新表按批次保存快照，失败时继续读取上次完成的批次。
CREATE TABLE IF NOT EXISTS kwai_collect_batches (
  seq BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  batch_id CHAR(32) NOT NULL UNIQUE,
  shop_key VARCHAR(191) COLLATE utf8mb4_bin NOT NULL,
  task_id VARCHAR(128) NOT NULL,
  start_date DATE NOT NULL,
  end_date DATE NOT NULL,
  status VARCHAR(16) NOT NULL,
  total_count INT NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at DATETIME NULL,
  INDEX kwai_by_shop(shop_key,status,seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 同一页重试只记一次，页回执和视频快照在同一事务内提交。
CREATE TABLE IF NOT EXISTS kwai_collect_pages (
  batch_id CHAR(32) NOT NULL,
  business_date DATE NOT NULL,
  page_no INT NOT NULL,
  PRIMARY KEY(batch_id,business_date,page_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS kwai_video_snapshots (
  batch_id CHAR(32) NOT NULL,
  business_date DATE NOT NULL,
  video_id VARCHAR(100) NOT NULL,
  item_id VARCHAR(100) NOT NULL,
  fields_json JSON NOT NULL,
  PRIMARY KEY(batch_id,business_date,video_id,item_id),
  INDEX kwai_by_day(business_date,batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 在飞书新增请求前占用业务键，超时或进程退出后不盲目再次新增。
CREATE TABLE IF NOT EXISTS kwai_feishu_creates (
  write_key CHAR(64) PRIMARY KEY,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
