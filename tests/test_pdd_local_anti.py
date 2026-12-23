"""验证图片取签接入 pdd-anti-content 本地生成器，不依赖真实网络或 Node 子进程。"""

import pytest

from pdd import anti_content
from pdd.client import PddClient


@pytest.fixture(autouse=True)
def close_local_worker():
    """测试间清理模块级 Node worker 槽位，避免假 worker 泄漏到下一个用例。"""
    anti_content._close_local_anti_worker()
    yield
    anti_content._close_local_anti_worker()


def test_generate_anti_content_reuses_worker_and_wraps_context(monkeypatch):
    workers = []

    class FakeWorker:
        def __init__(self):
            self.calls = []
            self.closed = False
            workers.append(self)

        def generate(self, server_time=None):
            self.calls.append(server_time)
            return f"anti-{len(self.calls)}", 1797900000000

        def close(self):
            self.closed = True

    monkeypatch.setattr(anti_content, "_create_local_anti_worker", FakeWorker)

    first = anti_content.generate_anti_content(123)
    second = anti_content.generate_anti_content(456)

    assert first.value == "anti-1"
    assert second.value == "anti-2"
    assert first.source == "generator"
    assert first.visit_time == ""
    assert first.referer == anti_content._LOCAL_ANTI_REFERER
    assert first.extra_headers["user-agent"] == anti_content._LOCAL_ANTI_USER_AGENT
    assert len(workers) == 1
    assert workers[0].calls == [123, 456]


def test_generate_anti_content_restarts_worker_after_error(monkeypatch):
    workers = []
    calls = {"count": 0}

    class FlakyWorker:
        def __init__(self):
            self.closed = False
            workers.append(self)

        def generate(self, server_time=None):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("worker exited")
            return "recovered-anti", 1797900000000

        def close(self):
            self.closed = True

    monkeypatch.setattr(anti_content, "_create_local_anti_worker", FlakyWorker)

    anti = anti_content.generate_anti_content(123)

    assert anti.value == "recovered-anti"
    assert len(workers) == 2
    assert workers[0].closed is True


def test_generate_anti_content_uses_remote_service_when_configured(monkeypatch):
    called = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "ok": True,
                "anti_content": "remote-anti",
                "server_time": 123,
                "referer": "https://mms.pinduoduo.com/goods/category?id=1",
                "user_agent": "remote-ua",
            }

    def fake_post(url, **kwargs):
        called.update({"url": url, **kwargs})
        return FakeResponse()

    monkeypatch.setattr(anti_content.requests, "post", fake_post)
    monkeypatch.setattr(
        anti_content,
        "_create_local_anti_worker",
        lambda: (_ for _ in ()).throw(AssertionError("不应启动本地 worker")),
    )
    monkeypatch.setenv("PDD_ANTI_SERVICE_URL", "http://127.0.0.1:18089/")
    monkeypatch.setenv("PDD_ANTI_SERVICE_TOKEN", "test-token")

    anti = anti_content.generate_anti_content(123)

    assert anti.value == "remote-anti"
    assert anti.source == "generator"
    assert anti.visit_time == ""
    assert anti.extra_headers["user-agent"] == "remote-ua"
    assert called["url"] == "http://127.0.0.1:18089/generate"
    assert called["json"] == {"server_time": 123}
    assert called["headers"]["X-Anti-Token"] == "test-token"


def test_missing_jsdom_dependencies_produce_actionable_error(monkeypatch, tmp_path):
    monkeypatch.setattr(anti_content, "_LOCAL_ANTI_PROJECT_DIR", tmp_path)
    monkeypatch.setattr(
        anti_content,
        "_load_local_anti_generator_class",
        lambda: type("FakeGenerator", (), {}),
    )

    with pytest.raises(anti_content.AntiContentMissing, match="npm ci"):
        anti_content._create_local_anti_worker()


def test_upload_trace_keeps_anti_diagnostic_message():
    from pdd.publish.upload_trace import _message

    exc = anti_content.AntiContentMissing(
        "pdd-anti-content 缺少 Node 依赖：请在该目录执行 npm ci"
    )
    assert "npm ci" in _message(exc)


def test_client_uses_generator_and_clears_stale_headers(monkeypatch):
    sentinel = anti_content.AntiContent(
        value="generated-anti",
        visit_time="",
        referer="https://mms.pinduoduo.com/goods/category?id=1",
        source="generator",
        extra_headers={"user-agent": "generated-ua"},
    )
    monkeypatch.setattr(anti_content, "generate_anti_content", lambda: sentinel)
    monkeypatch.setattr(
        anti_content,
        "capture_via_cdp",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不应触发 CDP 采集")),
    )
    client = PddClient(min_interval_ms=0)
    client.set_anti_content("old-anti")
    client._anti_headers.update(
        {
            "x-visit-time": "old-visit-time",
            "referer": "https://old.example/",
            "user-agent": "old-ua",
        }
    )

    got = client.ensure_anti(force=True)

    assert got is sentinel
    assert client._anti_content == "generated-anti"
    assert "x-visit-time" not in client._anti_headers
    assert client._anti_headers["referer"] == sentinel.referer
    assert client._anti_headers["user-agent"] == "generated-ua"


def test_legacy_ensure_anti_content_uses_generator(monkeypatch):
    sentinel = anti_content.AntiContent(
        value="legacy-generated", visit_time="", source="generator"
    )
    monkeypatch.setattr(anti_content, "generate_anti_content", lambda: sentinel)
    assert anti_content.ensure_anti_content(force_refresh=False) is sentinel
