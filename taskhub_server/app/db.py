# -*- coding: utf-8 -*-
"""恩零存储入口与本地 SQLite 建表。

知识点
------
- 标准库 ``sqlite3``：零依赖本地库，适合 MVP；WAL 提升并发读。
- 路径默认 ``taskhub_server/data/hub.db``，可用环境变量 ``TASKHUB_DB_PATH`` 覆盖。
- 生产 MySQL 使用独立数据库。同一个数据库由一个 Server 进程负责调度和更新协调。
"""

from __future__ import annotations

# os：读 TASKHUB_DB_PATH / TASKHUB_LEASE_SECONDS。
import os

# sqlite3：标准库嵌入式数据库。
import sqlite3

# threading：共享连接上串行化写（领取互斥）。
import threading

# Path：定位包内 data 目录。
from pathlib import Path

# contextlib：连接上下文。
from contextlib import contextmanager

# typing：生成器。
from typing import Iterator

# python-dotenv：读取仓库根目录数据库配置，不把其他配置注入进程。
from dotenv import dotenv_values

# 包根：taskhub_server/
_PKG_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_DB = _PKG_ROOT / "data" / "hub.db"
_ROOT_ENV = _PKG_ROOT / ".env"

STATUS_QUEUED = "排队中"
STATUS_RUNNING = "执行中"
STATUS_OK = "成功"
STATUS_SKIPPED = "已跳过"
STATUS_FAIL = "失败"
STATUS_SCHEDULED = "计划中"
STATUS_PAUSED = "已暂停"
STATUS_WAIT_UPSTREAM = "等待上游"
STATUS_PREP_RETRY = "等待重试"
FEISHU_PREP_JOB = "doudian_prepare_feishu"

ALL_STATUSES = (
    STATUS_SCHEDULED,
    STATUS_QUEUED,
    STATUS_PAUSED,
    STATUS_RUNNING,
    STATUS_OK,
    STATUS_SKIPPED,
    STATUS_FAIL,
    STATUS_WAIT_UPSTREAM,
    STATUS_PREP_RETRY,
)

# 领取租约默认秒数；超时未 ack 则回收为「排队中」。
DEFAULT_LEASE_SECONDS = 600
# 单次执行最大占用秒数；超过后拒绝续租并可强制回收，避免挂死任务永久占设备。
DEFAULT_MAX_RUN_SECONDS = 7200


def lease_seconds() -> int:
    raw = (os.getenv("TASKHUB_LEASE_SECONDS") or "").strip()
    if not raw:
        return DEFAULT_LEASE_SECONDS
    try:
        return max(30, int(float(raw)))
    except ValueError:
        return DEFAULT_LEASE_SECONDS


def max_run_seconds() -> int:
    """单轮「执行中」允许的最长墙钟时间（含续租）。

    上架会多次续租，但若业务子进程死锁仍持续 renew，设备会永远领不到新单。
    可用 ``TASKHUB_MAX_RUN_SECONDS`` 覆盖；下限不低于一个租约窗口。
    """
    raw = (os.getenv("TASKHUB_MAX_RUN_SECONDS") or "").strip()
    floor = lease_seconds()
    if not raw:
        return max(DEFAULT_MAX_RUN_SECONDS, floor * 6)
    try:
        return max(floor, int(float(raw)))
    except ValueError:
        return max(DEFAULT_MAX_RUN_SECONDS, floor * 6)


def resolve_db_path(explicit: str | Path | None = None) -> Path:
    """解析数据库文件路径。"""
    if explicit is not None:
        return Path(explicit)
    configured = os.getenv("TASKHUB_DB_PATH")
    if configured is None:
        configured = dotenv_values(_ROOT_ENV, interpolate=False).get("TASKHUB_DB_PATH")
    if configured and configured.strip():
        # 服务管理器可能使用不同工作目录。相对配置统一以仓库根为准。
        return (_PKG_ROOT.parent / Path(configured.strip()).expanduser()).resolve()
    return _DEFAULT_DB


def server_config() -> dict[str, str | None]:
    """合并开发仓库配置和进程环境。Compose 直接提供进程配置，已有键优先。"""
    return {**dotenv_values(_ROOT_ENV, interpolate=False), **os.environ}


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """打开连接：Row 工厂 + 外键 + WAL。"""
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """建表（幂等）。

    顺序必须是：建表 → 旧库补列 → 再建依赖新列的索引。
    否则已有无 ``priority`` 的库会在 ``CREATE INDEX`` 时报 no such column。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS dispatch_log_runs (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES dispatch_tasks(task_id) ON DELETE CASCADE,
            started_at REAL NOT NULL,
            finished_at REAL,
            device_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '状态未知'
        );
        CREATE INDEX IF NOT EXISTS dispatch_log_runs_task ON dispatch_log_runs(task_id, started_at);
        CREATE TABLE IF NOT EXISTS dispatch_log_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES dispatch_log_runs(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            created_at REAL NOT NULL,
            content TEXT NOT NULL,
            UNIQUE(run_id, seq)
        );
        CREATE INDEX IF NOT EXISTS dispatch_log_entries_expiry ON dispatch_log_entries(created_at);
        CREATE INDEX IF NOT EXISTS dispatch_log_entries_run ON dispatch_log_entries(run_id, id);

        CREATE TABLE IF NOT EXISTS product_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL UNIQUE,
            channel TEXT NOT NULL,
            shop TEXT NOT NULL,
            link_no TEXT NOT NULL DEFAULT '',
            record_id TEXT NOT NULL DEFAULT '',
            consumer TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            extra_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_product_queue
            ON product_tasks(channel, shop, status, id);
        CREATE INDEX IF NOT EXISTS idx_product_link
            ON product_tasks(channel, shop, link_no);

        CREATE TABLE IF NOT EXISTS workflow_members (
            task_id TEXT NOT NULL REFERENCES dispatch_tasks(task_id) ON DELETE CASCADE,
            run_key TEXT NOT NULL, workflow_id TEXT NOT NULL, workflow_name TEXT NOT NULL,
            upstream_task_id TEXT NOT NULL, PRIMARY KEY(task_id, run_key)
        );
        CREATE INDEX IF NOT EXISTS idx_workflow_parent ON workflow_members(upstream_task_id);
        CREATE INDEX IF NOT EXISTS idx_workflow_members ON workflow_members(workflow_id);
        CREATE TABLE IF NOT EXISTS agent_events (
            id INTEGER PRIMARY KEY,
            draft_id VARCHAR(36) NOT NULL, owner_id BIGINT NOT NULL, event_type VARCHAR(40) NOT NULL,
            task_id VARCHAR(64), created_ms BIGINT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_agent_events ON agent_events(draft_id,id);
        CREATE TABLE IF NOT EXISTS agent_operations (
            job TEXT NOT NULL, shop_key TEXT NOT NULL, record_id TEXT NOT NULL,
            prepare_id TEXT NOT NULL UNIQUE, publish_id TEXT UNIQUE,
            PRIMARY KEY(job,shop_key,record_id)
        );
        CREATE TABLE IF NOT EXISTS agent_approvals (
            draft_id TEXT PRIMARY KEY, versions TEXT NOT NULL, preflight_id TEXT,
            task_id TEXT UNIQUE, record_id TEXT, shop_key TEXT, decision TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_agent_publish ON agent_approvals(record_id,shop_key);
        CREATE TABLE IF NOT EXISTS agent_drafts (
            draft_id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, created INTEGER NOT NULL,
            job TEXT NOT NULL, payload_json TEXT NOT NULL, task_id TEXT, approved_at INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_agent_owner ON agent_drafts(owner_id, created);
        CREATE TABLE IF NOT EXISTS dispatch_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL UNIQUE,
            device_id TEXT NOT NULL DEFAULT '',
            job TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            env_packages_json TEXT NOT NULL DEFAULT '[]',
            priority INTEGER NOT NULL DEFAULT 0,
            schedule_type TEXT NOT NULL DEFAULT 'immediate',
            schedule_expr TEXT NOT NULL DEFAULT '',
            next_run_at TEXT,
            expires_at TEXT,
            consumer TEXT NOT NULL DEFAULT '',
            leased_until TEXT,
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS apps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_name TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            env_packages_json TEXT NOT NULL DEFAULT '[]',
            default_payload_json TEXT NOT NULL DEFAULT '{}',
            max_concurrency INTEGER NOT NULL DEFAULT 1,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_apps_enabled
            ON apps(enabled, job_name);

        CREATE TABLE IF NOT EXISTS devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL UNIQUE,
            max_concurrency INTEGER NOT NULL DEFAULT 3,
            ip_address TEXT NOT NULL DEFAULT '',
            mesh_node_id TEXT NOT NULL DEFAULT '',
            display_name TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            device_heartbeat_at TEXT,
            rpa_heartbeat_at TEXT,
            rpa_service TEXT NOT NULL DEFAULT '',
            rpa_meta_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS managed_update (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            state_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS shops (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop_key TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            channel TEXT NOT NULL DEFAULT '',
            platform TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS shop_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop_id INTEGER NOT NULL,
            account_name TEXT NOT NULL,
            login_id TEXT NOT NULL DEFAULT '',
            password TEXT NOT NULL DEFAULT '',
            login_device_ids_json TEXT NOT NULL DEFAULT '[]',
            note TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(shop_id, account_name),
            FOREIGN KEY(shop_id) REFERENCES shops(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_shop_accounts_shop
            ON shop_accounts(shop_id, enabled);
        """
    )
    _migrate_dispatch_columns(conn)
    _migrate_dispatch_log_runs(conn)
    # 旧库先补 finished_at 列，再给总览最近一天的执行结果建立覆盖索引。
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_finished_status ON dispatch_log_runs(finished_at, status)")
    _migrate_device_columns(conn)
    # 旧应用升级后每台设备默认只执行一个同类任务，避免突然放大请求量。
    if not any(row[1] == "max_concurrency" for row in conn.execute("PRAGMA table_info(apps)")):
        conn.execute("ALTER TABLE apps ADD COLUMN max_concurrency INTEGER NOT NULL DEFAULT 1")
    # CREATE TABLE IF NOT EXISTS 不会给旧库追加字段，已有账号默认为未绑定 / 无密码。
    account_columns = {row[1] for row in conn.execute("PRAGMA table_info(shop_accounts)")}
    # NULL 保留历史账号的设备配置，显式关闭蜂鸟则固定使用数据库。
    if "use_fnyunhao" not in account_columns:
        conn.execute("ALTER TABLE shop_accounts ADD COLUMN use_fnyunhao INTEGER NULL")
    if "login_device_ids_json" not in account_columns:
        conn.execute("ALTER TABLE shop_accounts ADD COLUMN login_device_ids_json TEXT NOT NULL DEFAULT '[]'")
    if "password" not in account_columns:
        conn.execute(
            "ALTER TABLE shop_accounts ADD COLUMN password TEXT NOT NULL DEFAULT ''"
        )
    # 历史表只保留迁移所需的列，调度器不再领取或回收其中的记录。
    product_columns = {row[1] for row in conn.execute("PRAGMA table_info(product_tasks)")}
    if product_columns:
        if "leased_until" not in product_columns:
            conn.execute("ALTER TABLE product_tasks ADD COLUMN leased_until TEXT")
        if "run_id" not in product_columns:
            conn.execute("ALTER TABLE product_tasks ADD COLUMN run_id TEXT NOT NULL DEFAULT ''")
    # 用户 / 角色 / 权限（管理端 JWT + RBAC）
    from .iam import ensure_iam_schema

    ensure_iam_schema(conn)
    # 店铺上架降级等动态设置仍需共享存储。
    from .settings import ensure_settings_schema

    ensure_settings_schema(conn)
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_dispatch_queue
            ON dispatch_tasks(status, priority, id);
        CREATE INDEX IF NOT EXISTS idx_dispatch_device
            ON dispatch_tasks(device_id, status, priority);
        CREATE INDEX IF NOT EXISTS idx_dispatch_next
            ON dispatch_tasks(status, next_run_at);
        CREATE INDEX IF NOT EXISTS idx_dispatch_lease
            ON dispatch_tasks(status, leased_until);
        """
    )
    conn.commit()


def _migrate_dispatch_log_runs(conn: sqlite3.Connection) -> None:
    """补齐旧批次元数据，从尚存的网关事件恢复可识别的执行结果。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(dispatch_log_runs)")}
    # 老批次没有可靠的输出，保留空值，避免把当前任务参数当作历史结果。
    for column in ("output_summary", "output_json"):
        if column not in columns:
            conn.execute(f"ALTER TABLE dispatch_log_runs ADD COLUMN {column} TEXT")
    if "status" in columns:
        return
    conn.execute("ALTER TABLE dispatch_log_runs ADD COLUMN finished_at REAL")
    conn.execute("ALTER TABLE dispatch_log_runs ADD COLUMN device_id TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE dispatch_log_runs ADD COLUMN status TEXT NOT NULL DEFAULT '状态未知'")
    conn.execute("""
        UPDATE dispatch_log_runs SET (finished_at, status) = (
            SELECT created_at, CASE
                WHEN content LIKE '网关：任务成功%' OR content LIKE '网关：本次执行完成%' THEN '成功'
                WHEN content LIKE '网关：任务失败%' OR content LIKE '网关：本次执行失败%' THEN '失败'
                WHEN content LIKE '网关：任务已跳过%' THEN '已跳过'
                WHEN content LIKE '网关：执行租约超时%' THEN '超时'
                WHEN content LIKE '网关：任务计划中%' THEN '等待重试'
                ELSE '状态未知' END
            FROM dispatch_log_entries WHERE run_id=dispatch_log_runs.id AND seq=0
        ) WHERE EXISTS (SELECT 1 FROM dispatch_log_entries WHERE run_id=dispatch_log_runs.id AND seq=0)
    """)
    conn.execute("""
        UPDATE dispatch_log_runs SET device_id = (
            SELECT substr(content, length('网关：设备 ') + 1,
                length(content) - length('网关：设备 ') - length(' 已领取任务'))
            FROM dispatch_log_entries WHERE run_id=dispatch_log_runs.id AND seq=-1
        ) WHERE EXISTS (
            SELECT 1 FROM dispatch_log_entries WHERE run_id=dispatch_log_runs.id
            AND seq=-1 AND content LIKE '网关：设备 % 已领取任务'
        )
    """)


def _migrate_dispatch_columns(conn: sqlite3.Connection) -> None:
    """旧库补列（CREATE IF NOT EXISTS 不会改已有表结构）。"""
    cols = {
        str(r[1])
        for r in conn.execute("PRAGMA table_info(dispatch_tasks)").fetchall()
    }
    if not cols:
        return
    alters: list[tuple[str, str]] = [
        ("priority", "INTEGER NOT NULL DEFAULT 0"),
        # 临时加急独立于长期优先级，老库升级时保持原顺序。
        ("manual_run", "INTEGER NOT NULL DEFAULT 0"),
        ("schedule_type", "TEXT NOT NULL DEFAULT 'immediate'"),
        ("schedule_expr", "TEXT NOT NULL DEFAULT ''"),
        ("next_run_at", "TEXT"),
        ("consumer", "TEXT NOT NULL DEFAULT ''"),
        ("leased_until", "TEXT"),
        ("shop_key", "TEXT NOT NULL DEFAULT ''"),
        ("account_name", "TEXT NOT NULL DEFAULT ''"),
        ("device_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("expires_at", "TEXT"),
    ]
    for name, decl in alters:
        if name not in cols:
            conn.execute(f"ALTER TABLE dispatch_tasks ADD COLUMN {name} {decl}")
    # 过期扫描：按 expires_at + status 过滤。
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_dispatch_expires "
        "ON dispatch_tasks(expires_at, status)"
    )


def _migrate_device_columns(conn: sqlite3.Connection) -> None:
    """旧库补齐设备心跳和管理员登记的 IP 地址。"""
    cols = {
        str(r[1])
        for r in conn.execute("PRAGMA table_info(devices)").fetchall()
    }
    if not cols:
        return
    alters: list[tuple[str, str]] = [
        ("max_concurrency", "INTEGER NOT NULL DEFAULT 3"),
        ("ip_address", "TEXT NOT NULL DEFAULT ''"),
        ("mesh_node_id", "TEXT NOT NULL DEFAULT ''"),
        ("device_heartbeat_at", "TEXT"),
        ("rpa_heartbeat_at", "TEXT"),
        ("rpa_service", "TEXT NOT NULL DEFAULT ''"),
        ("rpa_meta_json", "TEXT NOT NULL DEFAULT '{}'"),
    ]
    for name, decl in alters:
        if name not in cols:
            conn.execute(f"ALTER TABLE devices ADD COLUMN {name} {decl}")


def heartbeat_timeout_sec() -> int:
    """超过此时长未收到心跳视为离线（默认 90s）。"""
    raw = (os.getenv("TASKHUB_HEARTBEAT_TIMEOUT_SEC") or "").strip()
    if not raw:
        return 90
    try:
        return max(15, int(float(raw)))
    except ValueError:
        return 90


@contextmanager
def session(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """短事务上下文：成功 commit，异常 rollback。"""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


class Database:
    """为 FastAPI 管理共享连接与短事务。

    MySQL 用连接级命名锁约束活动 Server，进程内锁保护连接和更新协调器。
    断线后只在新操作开始时重连，由调用方通过幂等接口决定是否重试该次业务。
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        config = server_config() if db_path is None else {}
        selected = (config.get("TASKHUB_DB_BACKEND") or "").strip().lower()
        # 显式路径用于测试。普通开发启动可直接复用已配置的业务 MySQL 连接。
        has_mysql = any((config.get(key) or "").strip() for key in ("TASKHUB_MYSQL_HOST", "MYSQL_HOST"))
        self.backend = selected or ("mysql" if has_mysql else "sqlite")
        self._lock = threading.RLock()
        if self.backend == "sqlite":
            self.path = resolve_db_path(db_path)
            self._conn = connect(self.path)
            init_schema(self._conn)
        elif self.backend == "mysql":
            from .mysql_schema import init_mysql_schema

            self.path = None
            self._conn = self._connect_mysql()
            try:
                init_mysql_schema(self._conn)
            except BaseException:
                self._conn.close()
                raise
        else:
            raise ValueError("TASKHUB_DB_BACKEND 仅支持 sqlite 或 mysql")

    @staticmethod
    def _connect_mysql():
        from .mysql_db import connect_mysql
        from .mysql_schema import MYSQL_SERVER_LOCK_SQL

        conn = connect_mysql(fallback_config=dotenv_values(_ROOT_ENV, interpolate=False))
        try:
            # 持有此锁的连接同时执行写事务。旧连接掉线后，其他进程才能接管。
            acquired = conn.execute(MYSQL_SERVER_LOCK_SQL).fetchone()
            if not acquired or acquired[0] != 1:
                raise RuntimeError("此 MySQL 调度库已由另一个恩零 Server 使用")
        except BaseException:
            conn.close()
            raise
        return conn

    @property
    def lock(self):
        return self._lock if self.backend == "sqlite" else self._mysql_access()

    @contextmanager
    def _mysql_access(self):
        """归还连接前清除未提交事务，防止后一个请求误提交前一个请求的写入。"""
        with self._lock:
            if not self._conn.open:
                self._conn = self._connect_mysql()
            try:
                yield
            finally:
                if self._conn.open and self._conn.in_transaction:
                    self._conn.rollback()

    @property
    def conn(self):
        return self._conn

    @contextmanager
    def session(self):
        """在调用方已持有 ``db.lock`` 时使用，保持批量导入等操作的事务边界。"""
        if self.backend == "sqlite":
            with session(self.path) as conn:
                yield conn
        else:
            yield self._conn
            self._conn.commit()

    def check(self) -> None:
        """用实际数据库响应判断就绪，Redis 降级时任务仍可正常处理。"""
        with self.lock:
            self._conn.execute("SELECT 1").fetchone()

    def close(self) -> None:
        # 停止接收请求后，仍有可能存在即将退出的数据库线程。
        with self._lock:
            self._conn.close()
