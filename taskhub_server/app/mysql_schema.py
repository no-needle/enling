# -*- coding: utf-8 -*-
"""恩零的 MySQL 8.4 表结构。

InnoDB 负责事务、行锁和外键级联。表按父表在前、子表在后的顺序创建，
同一顺序也供迁移工具导入。时间戳和 JSON 沿用 SQLite 后端的字符串表示，
使现有的租约比较、空字符串判断和 JSON 解析继续使用原来的语义。
"""

# typing：仅让类型检查器导入连接适配器，避免建表模块和适配器互相加载。
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .mysql_db import MySQLConnection


# 此二进制排序规则区分大小写和尾部空格，保持 SQLite 标识符的等值比较语义。
MYSQL_COLLATION = "utf8mb4_0900_bin"
# 会话级锁按数据库区分，覆盖建表与种子数据。与事务内的领取行锁分开，
# 连接关闭时 MySQL 自动释放会话锁，下一次启动或离线迁移即可继续。
MYSQL_SERVER_LOCK_SQL = "SELECT GET_LOCK(CONCAT('taskhub:', SHA2(DATABASE(), 224)), 0)"
_TABLE_OPTIONS = f"ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4 COLLATE={MYSQL_COLLATION}"

# 按最大四字节编码计算，商品复合索引的三个 255 字符列共 3060 字节，
# 在默认 16 KiB InnoDB 页的 3072 字节索引上限内。UUID 和固定格式的时间戳
# 无需占用相同宽度。mesh_node_id 的 256 字符与管理 API 的长度限制一致。
#
# JSON 列用 LONGTEXT 保留旧数据的原始表示，包括空数组的文本比较和历史记录
# 的格式；MySQL JSON 函数可直接解析这些列。TEXT 默认值用括号写成 MySQL
# 表达式。数值主键使用有符号 BIGINT，能保存 SQLite 的 64 位整数 ID。
MYSQL_TABLE_DEFINITIONS = {
    "dispatch_tasks": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        task_id VARCHAR(64) NOT NULL UNIQUE,
        device_id VARCHAR(255) NOT NULL DEFAULT '',
        job VARCHAR(255) NOT NULL,
        payload_json LONGTEXT NOT NULL DEFAULT ('{}'),
        env_packages_json LONGTEXT NOT NULL DEFAULT ('[]'),
        priority BIGINT NOT NULL DEFAULT 0,
        manual_run INT NOT NULL DEFAULT 0,
        schedule_type VARCHAR(32) NOT NULL DEFAULT 'immediate',
        schedule_expr LONGTEXT NOT NULL DEFAULT (''),
        next_run_at VARCHAR(64),
        expires_at VARCHAR(64),
        consumer LONGTEXT NOT NULL DEFAULT (''),
        leased_until VARCHAR(64),
        status VARCHAR(64) NOT NULL,
        error LONGTEXT NOT NULL DEFAULT (''),
        created_at VARCHAR(64) NOT NULL,
        updated_at VARCHAR(64) NOT NULL,
        shop_key VARCHAR(255) NOT NULL DEFAULT '',
        account_name VARCHAR(255) NOT NULL DEFAULT '',
        device_ids_json LONGTEXT NOT NULL DEFAULT ('[]'),
        INDEX idx_dispatch_queue (status, priority, id),
        INDEX idx_dispatch_device (device_id, status, priority),
        INDEX idx_dispatch_next (status, next_run_at),
        INDEX idx_dispatch_lease (status, leased_until),
        INDEX idx_dispatch_expires (expires_at, status)
    """,
    "product_tasks": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        task_id VARCHAR(64) NOT NULL UNIQUE,
        channel VARCHAR(255) NOT NULL,
        shop VARCHAR(255) NOT NULL,
        link_no VARCHAR(255) NOT NULL DEFAULT '',
        record_id LONGTEXT NOT NULL DEFAULT (''),
        consumer LONGTEXT NOT NULL DEFAULT (''),
        status VARCHAR(64) NOT NULL,
        error LONGTEXT NOT NULL DEFAULT (''),
        note LONGTEXT NOT NULL DEFAULT (''),
        extra_json LONGTEXT NOT NULL DEFAULT ('{}'),
        created_at VARCHAR(64) NOT NULL,
        updated_at VARCHAR(64) NOT NULL,
        leased_until VARCHAR(64),
        run_id VARCHAR(64) NOT NULL DEFAULT '',
        INDEX idx_product_queue (channel, shop, status, id),
        INDEX idx_product_link (channel, shop, link_no)
    """,
    "apps": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        job_name VARCHAR(255) NOT NULL UNIQUE,
        display_name LONGTEXT NOT NULL DEFAULT (''),
        description LONGTEXT NOT NULL DEFAULT (''),
        env_packages_json LONGTEXT NOT NULL DEFAULT ('[]'),
        default_payload_json LONGTEXT NOT NULL DEFAULT ('{}'),
        max_concurrency INT NOT NULL DEFAULT 1,
        enabled BIGINT NOT NULL DEFAULT 1,
        created_at VARCHAR(64) NOT NULL,
        updated_at VARCHAR(64) NOT NULL,
        INDEX idx_apps_enabled (enabled, job_name)
    """,
    "devices": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        device_id VARCHAR(255) NOT NULL UNIQUE,
        max_concurrency INT NOT NULL DEFAULT 3,
        ip_address LONGTEXT NOT NULL DEFAULT (''),
        mesh_node_id VARCHAR(256) NOT NULL DEFAULT '',
        display_name LONGTEXT NOT NULL DEFAULT (''),
        note LONGTEXT NOT NULL DEFAULT (''),
        enabled BIGINT NOT NULL DEFAULT 1,
        device_heartbeat_at VARCHAR(64),
        rpa_heartbeat_at VARCHAR(64),
        rpa_service LONGTEXT NOT NULL DEFAULT (''),
        rpa_meta_json LONGTEXT NOT NULL DEFAULT ('{}'),
        created_at VARCHAR(64) NOT NULL,
        updated_at VARCHAR(64) NOT NULL
    """,
    "managed_update": """
        id BIGINT NOT NULL PRIMARY KEY CHECK (id = 1),
        state_json LONGTEXT NOT NULL
    """,
    "shops": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        shop_key VARCHAR(255) NOT NULL UNIQUE,
        name LONGTEXT NOT NULL,
        channel LONGTEXT NOT NULL DEFAULT (''),
        platform LONGTEXT NOT NULL DEFAULT (''),
        note LONGTEXT NOT NULL DEFAULT (''),
        enabled BIGINT NOT NULL DEFAULT 1,
        created_at VARCHAR(64) NOT NULL,
        updated_at VARCHAR(64) NOT NULL
    """,
    "shop_accounts": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        shop_id BIGINT NOT NULL,
        account_name VARCHAR(255) NOT NULL,
        login_id LONGTEXT NOT NULL DEFAULT (''),
        password LONGTEXT NOT NULL DEFAULT (''),
        login_device_ids_json LONGTEXT NOT NULL DEFAULT ('[]'),
        note LONGTEXT NOT NULL DEFAULT (''),
        enabled BIGINT NOT NULL DEFAULT 1,
        created_at VARCHAR(64) NOT NULL,
        updated_at VARCHAR(64) NOT NULL,
        UNIQUE KEY uq_shop_account (shop_id, account_name),
        INDEX idx_shop_accounts_shop (shop_id, enabled),
        FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE CASCADE
    """,
    "admin_users": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        username VARCHAR(255) NOT NULL UNIQUE,
        password_hash LONGTEXT NOT NULL,
        display_name LONGTEXT NOT NULL DEFAULT (''),
        enabled BIGINT NOT NULL DEFAULT 1,
        created_at VARCHAR(64) NOT NULL,
        updated_at VARCHAR(64) NOT NULL
    """,
    "admin_roles": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        role_key VARCHAR(255) NOT NULL UNIQUE,
        display_name LONGTEXT NOT NULL DEFAULT (''),
        description LONGTEXT NOT NULL DEFAULT (''),
        permissions_json LONGTEXT NOT NULL DEFAULT ('[]'),
        created_at VARCHAR(64) NOT NULL,
        updated_at VARCHAR(64) NOT NULL
    """,
    "admin_user_roles": """
        user_id BIGINT NOT NULL,
        role_id BIGINT NOT NULL,
        PRIMARY KEY (user_id, role_id),
        FOREIGN KEY (user_id) REFERENCES admin_users(id) ON DELETE CASCADE,
        FOREIGN KEY (role_id) REFERENCES admin_roles(id) ON DELETE CASCADE
    """,
    "agent_events": """
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
            draft_id VARCHAR(36) NOT NULL, owner_id BIGINT NOT NULL, event_type VARCHAR(40) NOT NULL,
            task_id VARCHAR(64), created_ms BIGINT NOT NULL, INDEX idx_agent_events(draft_id,id)
    """,
    "agent_operations": """
        job VARCHAR(128) NOT NULL, shop_key VARCHAR(255) NOT NULL, record_id VARCHAR(128) NOT NULL,
        prepare_id VARCHAR(64) NOT NULL UNIQUE, publish_id VARCHAR(64) UNIQUE,
        PRIMARY KEY(job,shop_key,record_id)
    """,
    "agent_approvals": """
        draft_id VARCHAR(36) NOT NULL PRIMARY KEY, versions TEXT NOT NULL, preflight_id VARCHAR(64),
        task_id VARCHAR(64) UNIQUE, record_id VARCHAR(128), shop_key VARCHAR(255), decision LONGTEXT,
        INDEX idx_agent_publish(record_id,shop_key)
    """,
    "agent_drafts": """
        draft_id VARCHAR(36) NOT NULL PRIMARY KEY, owner_id BIGINT NOT NULL, created BIGINT NOT NULL,
        job VARCHAR(128) NOT NULL, payload_json TEXT NOT NULL, task_id VARCHAR(64), approved_at BIGINT,
        INDEX idx_agent_owner(owner_id, created)
    """,
    "hub_settings": """
        `key` VARCHAR(255) NOT NULL PRIMARY KEY,
        value_json LONGTEXT NOT NULL DEFAULT ('{}'),
        updated_at VARCHAR(64) NOT NULL
    """,
    "workflow_members": """
        task_id VARCHAR(64) NOT NULL, run_key VARCHAR(64) NOT NULL,
        workflow_id VARCHAR(64) NOT NULL, workflow_name VARCHAR(255) NOT NULL,
        upstream_task_id VARCHAR(64) NOT NULL, PRIMARY KEY(task_id, run_key),
        INDEX idx_workflow_members(workflow_id),
        FOREIGN KEY (task_id) REFERENCES dispatch_tasks(task_id) ON DELETE CASCADE
    """,
    "dispatch_log_runs": """
        id VARCHAR(64) NOT NULL PRIMARY KEY,
        task_id VARCHAR(64) NOT NULL,
        started_at DOUBLE NOT NULL,
        finished_at DOUBLE,
        output_summary VARCHAR(128),
        output_json MEDIUMTEXT,
        device_id VARCHAR(255) NOT NULL DEFAULT '',
        status VARCHAR(64) NOT NULL DEFAULT '状态未知',
        INDEX dispatch_log_runs_task (task_id, started_at),
        FOREIGN KEY (task_id) REFERENCES dispatch_tasks(task_id) ON DELETE CASCADE
    """,
    "dispatch_log_entries": """
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        run_id VARCHAR(64) NOT NULL,
        seq BIGINT NOT NULL,
        created_at DOUBLE NOT NULL,
        content LONGTEXT NOT NULL,
        UNIQUE KEY uq_dispatch_log_entry (run_id, seq),
        INDEX dispatch_log_entries_expiry (created_at),
        INDEX dispatch_log_entries_run (run_id, id),
        FOREIGN KEY (run_id) REFERENCES dispatch_log_runs(id) ON DELETE CASCADE
    """,
}


def init_mysql_schema(conn: "MySQLConnection") -> None:
    """在业务事务开始前建表，并提交供领取事务锁定的唯一行。"""
    # MySQL DDL 隐式提交。表全部就绪后再提交互斥行，后续 BEGIN IMMEDIATE
    # 才能通过 SELECT ... FOR UPDATE 锁定一个确定存在的主键。
    for table, columns in MYSQL_TABLE_DEFINITIONS.items():
        conn.execute(f"CREATE TABLE IF NOT EXISTS `{table}` ({columns}) {_TABLE_OPTIONS}")
    # 定时轮次与重复创建检查都按入口查找子任务，旧库同步补索引。
    if not conn.execute("SELECT 1 FROM information_schema.statistics WHERE table_schema=DATABASE() "
                        "AND table_name='workflow_members' AND index_name='idx_workflow_parent'").fetchone():
        conn.execute("CREATE INDEX idx_workflow_parent ON workflow_members(upstream_task_id)")
    # 旧账号保持 NULL，升级时不改变原来的接码来源。
    if conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = DATABASE() "
        "AND table_name = 'shop_accounts' AND column_name = 'use_fnyunhao'"
    ).fetchone() is None:
        conn.execute("ALTER TABLE shop_accounts ADD COLUMN use_fnyunhao TINYINT NULL")
    # 两列分别检查，部署中断后再次启动仍能补齐历史表结构。
    for column, kind in (("output_summary", "VARCHAR(128)"), ("output_json", "MEDIUMTEXT")):
        if conn.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = DATABASE() "
            f"AND table_name = 'dispatch_log_runs' AND column_name = '{column}'"
        ).fetchone() is None:
            conn.execute(f"ALTER TABLE dispatch_log_runs ADD COLUMN {column} {kind}")
    # 生产历史批次较多，总览只扫描有结束时间的最近一天，避免反复读取整张日志批次表。
    if conn.execute(
        "SELECT 1 FROM information_schema.statistics WHERE table_schema = DATABASE() "
        "AND table_name = 'dispatch_log_runs' AND index_name = 'idx_runs_finished_status'"
    ).fetchone() is None:
        conn.execute("CREATE INDEX idx_runs_finished_status ON dispatch_log_runs(finished_at, status)")
    # 老部署的调度表也需要一次性加急标记，不重写原有任务优先级。
    if conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = DATABASE() "
        "AND table_name = 'dispatch_tasks' AND column_name = 'manual_run'"
    ).fetchone() is None:
        conn.execute("ALTER TABLE dispatch_tasks ADD COLUMN manual_run INT NOT NULL DEFAULT 0")
    # 旧设备随迁移获得默认总上限，不改动运行中的任务。
    if conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = DATABASE() "
        "AND table_name = 'devices' AND column_name = 'max_concurrency'"
    ).fetchone() is None:
        conn.execute("ALTER TABLE devices ADD COLUMN max_concurrency INT NOT NULL DEFAULT 3")
    # CREATE IF NOT EXISTS 不会给线上已有的应用表补列，启动时只迁移一次。
    if conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = DATABASE() "
        "AND table_name = 'apps' AND column_name = 'max_concurrency'"
    ).fetchone() is None:
        conn.execute("ALTER TABLE apps ADD COLUMN max_concurrency INT NOT NULL DEFAULT 1")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS taskhub_write_lock "
        f"(id TINYINT NOT NULL PRIMARY KEY CHECK (id = 1)) {_TABLE_OPTIONS}"
    )
    conn.execute("INSERT INTO taskhub_write_lock (id) VALUES (1) ON DUPLICATE KEY UPDATE id = 1")
    conn.commit()
