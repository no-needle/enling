"""用离线分页及影刀字段样本验证快手采集、同步与交付边界。"""

from datetime import date  # 固定历史补采日期。
from types import SimpleNamespace  # 构造离线客户端。

import pytest  # 注入网络替身并校验异常。

from applications.feishu_kwai_video_sync.src.rules import _changes
from applications.feishu_kwai_delivery_check.src.rules import _deliveries
from domains.kwai_video.dates import _days
from kwaixiaodian.collect.video import _collect_day, _fields

DAY = date(2025, 1, 2)


def _item(n):
    return dict(photoId=str(n), itemId="2", promoterId="3", timeMillis=1700000000000,
                data=[{"value": i} for i in range(10)], itemUrl="https://example.org/item")


def test_pages(monkeypatch):
    calls = []
    monkeypatch.setenv("KWAI_PAGE_SIZE", "1")

    def request(**kw):
        calls.append(kw)
        return {"data": {"total": 2, "data": [_item(kw["page_num"])]}}

    rows = _collect_day(SimpleNamespace(photo_list=request), DAY)
    assert len(calls) == len(rows) == 2
    assert calls[0]["time_range"] == "CUSTOMIZED_DAY"
    assert calls[0]["compare_end"] == "2025-01-01"
    assert rows[1]["退款金额"] == 9 and rows[1]["商品ID"] == "2"
    assert len(_days({"start_date": "2025-01-01", "end_date": "2025-01-02"})) == 2


@pytest.mark.parametrize("items", [[], [_item(1), _item(1)]])
def test_incomplete_page(items):
    with pytest.raises(ValueError):
        _collect_day(SimpleNamespace(photo_list=lambda **kw: {"data": {"total": 2, "data": items}}), DAY)


def test_idempotent_sync_and_delivery_window():
    row = _fields(_item(1234567890123456789), DAY)
    new, changes = _changes([row], [])
    assert not changes and new[0]["fields"]["视频ID"] == "1234567890123456789"
    assert _changes([row], new) == ([], [])
    assert _changes([row, dict(row)], []) == (new, [])
    with pytest.raises(ValueError, match="冲突"):
        _changes([row, {**row, "成交金额": 99}], [])
    fields = {"平台": "快手", "交付状态": "待交付", "达人ID_商品ID": "3_2",
              "订单审核时间": row["发布日期"] - 30 * 86400000}
    records = [{"record_id": "x", "fields": fields}]
    assert _deliveries([row], records)[0]["fields"]["校验视频链接"] == row["视频链接"]
    fields["订单审核时间"] -= 1
    assert not _deliveries([row], records)
    fields["订单审核时间"] = row["发布日期"] + 1
    assert not _deliveries([row], records)


def test_snapshots_ignore_partial_and_cross_shop():
    import sqlite3  # 用内存库执行实际快照筛选语句，不接生产数据库。
    from domains.kwai_video.repository import read_snapshots

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE kwai_collect_batches(seq, batch_id, shop_key, status, start_date, end_date);
        CREATE TABLE kwai_video_snapshots(batch_id, business_date, fields_json);
        INSERT INTO kwai_collect_batches VALUES
          (1,'a','shop','complete','2025-01-01','2025-01-02'),
          (2,'b','shop','failed','2025-01-01','2025-01-02'),
          (3,'c','shop','complete','2025-01-02','2025-01-02'),
          (4,'d','other','complete','2025-01-01','2025-01-02');
        INSERT INTO kwai_video_snapshots VALUES
          ('a','2025-01-01','{"v":1}'),('a','2025-01-02','{"v":2}'),
          ('b','2025-01-01','{"v":3}'),('d','2025-01-02','{"v":4}');
    """)
    cursor = db.cursor()
    adapter = SimpleNamespace(execute=lambda sql, args: cursor.execute(sql.replace("%s", "?"), args),
                              fetchone=cursor.fetchone, fetchall=cursor.fetchall)
    assert read_snapshots(adapter, "shop", {"batch_id": "a"}, False) == [{"v": 1}]
    with pytest.raises(ValueError):
        read_snapshots(adapter, "shop", {"batch_id": "d"}, False)
    db.close()


def test_employee_login_and_sms(monkeypatch):
    from kwaixiaodian.browser import auth

    # 用影刀 XML 的选择器模拟页面状态转换，不打开外网或发送真实短信。
    steps = ["div.account-type__item", "账号登录", 'input[placeholder="请输入手机号"]',
             'input[type=password]', "button.kwaishop-login-pc-btn", ".input-area .send",
             'input[placeholder="请输入验证码"]', "button.sp-button"]
    entered = []

    class Element:
        def __init__(self, selector):
            self.selector = selector
            self.first = self

        def filter(self, **kwargs):
            return self

        def is_visible(self):
            if not steps:
                return "linkMenu" in self.selector or self.selector == "模拟店铺"
            return self.selector == steps[0] or (self.selector == 'input[type=password]' and len(steps) == 6)

        def click(self):
            assert self.selector == steps.pop(0)
            if not steps:
                page.url = auth.COLLAB_REFERER

        def fill(self, text):
            entered.append(text)
            self.click()

    page = SimpleNamespace(url="https://login.kwaixiaodian.com/", locator=Element,
                           get_by_text=lambda text, **kw: Element(text),
                           wait_for_timeout=lambda ms: None)
    page.frame_locator = lambda selector: SimpleNamespace(first=page)
    monkeypatch.setattr(auth, "wait_sms_code", lambda phone, **kw: "mock-code")
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=iter(range(0, 500, 10)).__next__))
    auth._authenticate(page, {"login_id": "test", "password": "mock", "phone": "test"}, "模拟店铺")
    assert entered == ["test", "mock", "mock-code"]


@pytest.mark.parametrize("dry", [True, False])
def test_feishu_sync_without_login(monkeypatch, dry):
    from contextlib import nullcontext  # 连接替身无需访问真实 MySQL。
    from unittest.mock import MagicMock  # 观察飞书调用，不对外写入。
    from domains.kwai_sync import sync
    import taskhub_db as db
    from taskhub_feishu import bitable

    cur = MagicMock()
    cur.fetchone.side_effect = [{"acquired": 1}, None]
    api = MagicMock()
    api.list_records.return_value = []
    api.batch_create_records.return_value = {"records": [{}]}
    monkeypatch.setattr(db, "MysqlClient", lambda: SimpleNamespace(connection=lambda: nullcontext((MagicMock(), cur))))
    monkeypatch.setattr(bitable, "BitableClient", lambda **kw: api)
    monkeypatch.setattr("domains.kwai_video.snapshots.read_snapshots", lambda *args: [_fields(_item(1), DAY)])
    for key in ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "KWAI_VIDEO_APP_TOKEN", "KWAI_VIDEO_TABLE_ID"):
        monkeypatch.setenv(key, "example")
    monkeypatch.setenv("KWAI_SHOP_FIELD", "店铺编号")
    from applications.feishu_kwai_video_sync.main import run
    result = run({"shop_key": "shop", "dry_run": dry})
    assert result["created"] == 1 and api.batch_create_records.call_count == int(not dry)
    if not dry:
        assert api.batch_create_records.call_args.args[2][0]["fields"]["店铺编号"] == "shop"


def test_page_and_create_guard():
    from unittest.mock import MagicMock  # 模拟首次占位和回报丢失后的再次提交。
    from domains.kwai_sync.sync import _reserve_creates
    from kwaixiaodian.collect.video import _read_page
    client = SimpleNamespace(photo_list=lambda **kw: {"data":{"total":3,"data":[_item(3)]}})
    total, rows = _read_page(client, DAY, 2, 2, 3)
    assert total == 3 and len(rows) == 1
    with pytest.raises(ValueError, match="总数"):
        _read_page(client, DAY, 2, 2, 4)
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [None, {"write_key":"test"}]
    part = [{"fields":rows[0]}]
    _reserve_creates(conn, cur, "table", "shop", part)
    with pytest.raises(RuntimeError, match="已有发送记录"):
        _reserve_creates(conn, cur, "table", "shop", part)
    assert conn.commit.call_count == cur.executemany.call_count == 1


def test_query_field_allowlist(monkeypatch):
    from applications.feishu_query_records import main as query_records
    for name in ("FEISHU_APP_ID","FEISHU_APP_SECRET","FEISHU_QUERY_APP_TOKEN","FEISHU_QUERY_TABLE_ID"):
        monkeypatch.setenv(name, "example")
    monkeypatch.setenv("FEISHU_QUERY_FIELDS", "单号")
    rows = [{"record_id":"one","fields":{"单号":"x","其它":"仅留在飞书"}}]
    monkeypatch.setattr(query_records, "BitableClient", lambda **kw: SimpleNamespace(list_records=lambda *a, **k:rows))
    assert query_records.run({})["items"] == [{"record_id":"one","fields":{"单号":"x"}}]
