"""用临时 SQLite 验证离线迁移的源库保护和旧库升级行为。"""

# contextlib：退出测试时释放 SQLite 句柄，使 Windows 能清理临时目录。
from contextlib import closing
# sqlite3：用独立连接验证源文件在导入期间确实拒绝第二个写者。
import sqlite3

# pytest：参数化验证两个队列及维护门闩，monkeypatch 隔离实际 MySQL 配置。
import pytest

from taskhub_server import migrate_mysql
from taskhub_server.app import mysql_db
from taskhub_server.app.db import STATUS_QUEUED, STATUS_RUNNING, connect, init_schema


def test_migration_upgrades_wal_snapshot_while_source_is_locked(tmp_path, monkeypatch):
    path = tmp_path / "旧库 hub.db"
    with closing(connect(path)) as source:
        init_schema(source)
        source.execute("PRAGMA wal_autocheckpoint = 0")
        # 模拟租约字段升级前的商品表，同时让任务仍处于 WAL 文件中。
        source.execute("ALTER TABLE product_tasks DROP COLUMN run_id")
        source.execute(
            "INSERT INTO product_tasks(id, task_id, channel, shop, status, created_at, updated_at) "
            "VALUES (42, 'prod-legacy', '渠道', '店铺', ?, '', '')",
            (STATUS_QUEUED,),
        )
        source.commit()

        def inspect_snapshot(snapshot, _target):
            columns = {row[1] for row in snapshot.execute("PRAGMA table_info(product_tasks)")}
            assert "run_id" in columns
            row = snapshot.execute("SELECT id, status, run_id FROM product_tasks").fetchone()
            assert tuple(row) == (42, STATUS_QUEUED, "")
            with closing(sqlite3.connect(path, timeout=0)) as competitor:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    competitor.execute("BEGIN IMMEDIATE")
            return {"product_tasks": 1}

        # 复用尚未启用事务的句柄作为占位目标，检查迁移的 SQLite 侧，无需 MySQL 实例。
        monkeypatch.setattr(mysql_db, "connect_mysql", lambda: sqlite3.connect(":memory:"))
        monkeypatch.setattr(migrate_mysql, "_import_snapshot", inspect_snapshot)
        assert migrate_mysql.migrate(path) == {"product_tasks": 1}

        assert "run_id" not in {row[1] for row in source.execute("PRAGMA table_info(product_tasks)")}
        # 导入完成后，源库的写锁必须立即释放。
        source.execute("BEGIN IMMEDIATE")
        source.rollback()


@pytest.mark.parametrize("activity", ["dispatch", "product", "managed_update"])
def test_migration_refuses_active_source(tmp_path, monkeypatch, activity):
    path = tmp_path / "hub.db"
    with closing(connect(path)) as source:
        init_schema(source)
        if activity == "dispatch":
            source.execute(
                "INSERT INTO dispatch_tasks(task_id, job, status, created_at, updated_at) "
                "VALUES ('dispatch-active', 'job', ?, '', '')",
                (STATUS_RUNNING,),
            )
        elif activity == "product":
            source.execute(
                "INSERT INTO product_tasks(task_id, channel, shop, status, created_at, updated_at) "
                "VALUES ('product-active', '渠道', '店铺', ?, '', '')",
                (STATUS_RUNNING,),
            )
        else:
            source.execute("INSERT INTO managed_update(id, state_json) VALUES (1, '{\"phase\": \"drain\"}')")
        source.commit()
    monkeypatch.setattr(mysql_db, "connect_mysql", lambda: pytest.fail("不应连接目标库"))
    with pytest.raises(migrate_mysql.MigrationError, match="仍有执行中任务|未结束的维护批次"):
        migrate_mysql.migrate(path)
