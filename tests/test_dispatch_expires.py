"""调度任务过期：解析与扫过期。"""

from datetime import datetime, timedelta, timezone

import pytest

from taskhub_server.app import db as dbmod
from taskhub_server.app import store
from taskhub_server.app.db import STATUS_FAIL, STATUS_QUEUED
from taskhub_server.app.schedule_util import format_iso, resolve_expires_at

_SHANGHAI = timezone(timedelta(hours=8), name="Asia/Shanghai")


def test_resolve_never_and_default():
    assert resolve_expires_at() is None
    assert resolve_expires_at(expire_preset="never") is None


def test_resolve_expire_in_sec():
    now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
    out = resolve_expires_at(expire_in_sec=3600, now=now)
    assert out == format_iso(now + timedelta(hours=1))


def test_resolve_next_midnight_shanghai():
    # UTC 07:00 = 上海 15:00 → 次日 00:00 上海 = 当日 16:00 UTC
    now = datetime(2026, 12, 5, 7, 0, 0, tzinfo=timezone.utc)
    out = resolve_expires_at(expire_preset="next_midnight", now=now)
    expected_local = datetime(2026, 12, 6, 0, 0, 0, tzinfo=_SHANGHAI)
    assert out == format_iso(expected_local)


def test_resolve_absolute_rejects_past():
    now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="不能早于"):
        resolve_expires_at(
            expires_at=format_iso(now - timedelta(minutes=1)), now=now
        )


@pytest.fixture
def dispatch_conn(tmp_path):
    path = tmp_path / "expire.sqlite3"
    conn = dbmod.connect(path)
    dbmod.init_schema(conn)
    store.ensure_default_apps(conn)
    conn.commit()
    yield conn
    conn.close()


def test_expire_due_marks_failed(dispatch_conn):
    conn = dispatch_conn
    past = format_iso(datetime.now(timezone.utc) - timedelta(minutes=1))
    row = store.create_dispatch_task(
        conn,
        job="doudian_publish",
        payload={"mode": "once"},
        expire_in_sec=3600,
    )
    assert row.get("expires_at")
    conn.execute(
        "UPDATE dispatch_tasks SET expires_at = ?, status = ? WHERE task_id = ?",
        (past, STATUS_QUEUED, row["task_id"]),
    )
    n = store.expire_due_dispatch(conn)
    assert n == 1
    got = store.get_dispatch_by_id(conn, row["task_id"])
    assert got["status"] == STATUS_FAIL
    assert got["error"] == "expired"


def test_take_skips_expired(dispatch_conn):
    conn = dispatch_conn
    past = format_iso(datetime.now(timezone.utc) - timedelta(seconds=5))
    row = store.create_dispatch_task(
        conn,
        job="doudian_publish",
        payload={"mode": "once"},
        device_id="box-x",
        assign_device=True,
    )
    conn.execute(
        "UPDATE dispatch_tasks SET expires_at = ? WHERE task_id = ?",
        (past, row["task_id"]),
    )
    conn.commit()
    taken = store.take_dispatch_task(conn, device_id="box-x")
    assert taken is None
    got = store.get_dispatch_by_id(conn, row["task_id"])
    assert got["status"] == STATUS_FAIL
    assert got["error"] == "expired"


def test_create_default_never_expires(dispatch_conn):
    row = store.create_dispatch_task(
        conn=dispatch_conn, job="doudian_publish", payload={}
    )
    assert row.get("expires_at") in (None, "")
