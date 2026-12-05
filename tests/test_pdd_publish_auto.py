"""用替身覆盖拼多多单次取单与实际发布报文的衔接。"""

# SimpleNamespace：构造飞书加载器与拼多多建壳结果所需的少量属性。
from types import SimpleNamespace

# Mock：代替外部网关，断言失败时没有领取商品任务。
from unittest.mock import Mock

from apps import pdd_publish
from pdd.publish import auto, pipeline


def test_once_stops_before_taking_task_when_session_expired(monkeypatch):
    hub = Mock()
    monkeypatch.setattr(auto, "TaskHubClient", hub)
    monkeypatch.setattr(pdd_publish, "PddClient", Mock())
    monkeypatch.setattr(auto, "probe_session", lambda client: {"ok": False, "expired": True})

    result = pdd_publish.run({"mode": "once", "shop": "测试店", "auto_login": False})

    assert result["login"]["status"] == "session_expired"
    hub.assert_not_called()


def test_once_falls_back_to_default_account_session(monkeypatch, tmp_path):
    """没传 account 时用多账号仓库的默认账号，别去读单账号旧文件。

    真机事故：浏览器刚登录、刚保存的是 pdd/.pdd_sessions/<别名>.json，
    而 pdd/.pdd_session.json 还是三天前的 Cookie，探针据此报「会话已过期」。
    """
    seen = {}

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def load_session(self):
            return None

        def flush(self):
            return None

    monkeypatch.setattr(pdd_publish, "PddClient", FakeClient)
    hub = Mock()
    hub.take_task.return_value = None
    monkeypatch.setattr(auto, "TaskHubClient", lambda: hub)
    monkeypatch.setattr(auto, "probe_session", lambda client: {"ok": True, "expired": False})
    monkeypatch.setattr(
        "pdd.session.store.AccountStore.default_alias", lambda self: "测试-旗舰店", raising=True
    )

    result = pdd_publish.run({"mode": "once", "shop": "测试店", "auto_login": False})

    assert result["ok"] and result["count"] == 0
    assert seen["account"] == "测试-旗舰店"
    assert seen["session_path"] is None


def test_once_fetches_feishu_uploads_ordered_images_submits_and_acks(monkeypatch, tmp_path):
    events = []
    client = Mock()
    client.load_session.side_effect = lambda: events.append("加载会话")
    monkeypatch.setattr(pdd_publish, "PddClient", lambda **kwargs: client)
    monkeypatch.setattr(pdd_publish, "_refresh_shop", lambda shop: (
        events.append("校验会话") or {"ok": True}, "测试店别名"
    ))
    task = {"task_id": "task-1", "record_id": "rec001"}
    hub = Mock()
    hub.take_task.side_effect = lambda *args, **kwargs: events.append("领取任务") or task
    hub.ack_task.side_effect = lambda *args, **kwargs: events.append("确认任务")
    monkeypatch.setattr(auto, "TaskHubClient", lambda: hub)
    record = {"record_id": "rec001", "fields": {
        "链接长标题": "用于自动发布链路测试的商品",
        "售价元": 30, "库存": 10, "类目ID": "1,2,3,0", "cost_template_id": 42,
    }}
    loader = SimpleNamespace(client=Mock(), get_product_record=Mock(
        side_effect=lambda rid: events.append("读取飞书") or record
    ))
    monkeypatch.setattr(auto, "build_loader", lambda **kwargs: loader)
    monkeypatch.setattr(auto, "write_publish_result", Mock(return_value={"ok": True}))

    def prepare(product, *, work_dir, bitable):
        events.append("下载素材")
        assert bitable is loader.client
        for folder in ("pc", "detail"):
            directory = work_dir / auto.DEFAULT_FOLDERS[folder]
            directory.mkdir(parents=True)
            (directory / f"{folder}.jpg").write_bytes(b"mock-image")
        return work_dir

    class Galerie:
        bucket_tag = "test"

        def upload_image(self, path):
            events.append(f"上传 {path.name}")
            assert path.is_file()
            return f"https://img.pddpic.com/test/{path.name}"

    monkeypatch.setattr(auto, "prepare_images", prepare)
    monkeypatch.setattr(pipeline, "PddGalerie", lambda client: Galerie())
    monkeypatch.setattr(pipeline, "create_goods", lambda client: SimpleNamespace(
        goods_id=123, goods_commit_id="456"
    ))
    commit = Mock()
    commit.save_body.return_value = {"result": True}
    commit.submit.side_effect = lambda body: events.append("提交商品") or {"result": True}
    monkeypatch.setattr(pipeline, "GoodsCommit", lambda client: commit)
    monkeypatch.setattr(pipeline, "_ensure_short_title", lambda *args: "测试商品短标题")

    result = pdd_publish.run({
        "mode": "once", "shop": "测试店", "verify": False,
        "asset_dir": str(tmp_path), "report_path": str(tmp_path / "report.json"),
    })

    assert result["ok"] and result["acknowledged"] and result["report"]["submitted"]
    assert events == [
        "校验会话", "加载会话", "领取任务", "读取飞书", "下载素材",
        "上传 pc.jpg", "上传 detail.jpg", "提交商品", "确认任务",
    ]
    body = commit.submit.call_args.args[0]
    commit.save_body.assert_called_once_with(body)
    hub.ack_task.assert_called_once_with(task, ok=True, error="")
    assert body["cat_ids"] == [1, 2, 3, 0]
    assert body["cost_template_id"] == 42
    assert [(image["type"], image["url"]) for image in body["gallery"]] == [
        (1, "https://img.pddpic.com/test/pc.jpg"),
        (2, "https://img.pddpic.com/test/detail.jpg"),
    ]
