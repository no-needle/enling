# -*- coding: utf-8 -*-
"""详情图 file_id 并发登记与步骤计时的回归测试。"""

from types import SimpleNamespace
import json
import threading
import time

import pytest

from pdd.client import PddClient, PddApiError
from pdd.galerie import GalerieError
from pdd.publish import file_id_registry, pipeline


def _base_client() -> PddClient:
    cli = PddClient(delay_range_ms=(0, 0), auto_persist=False)
    cli.session.cookies.set("sessionid", "cookie-value", domain=".pinduoduo.com", path="/")
    cli.set_anti_content("anti-value")
    cli._anti_headers = {"x-visit-time": "123", "referer": "https://mms.pinduoduo.com/"}
    return cli


def test_step_elapsed_belongs_to_current_step(monkeypatch):
    ticks = iter([101.25, 103.75])

    class FakeTime:
        @staticmethod
        def monotonic():
            return next(ticks)

        @staticmethod
        def strftime(fmt, *args):
            return "2026-01-01 00:00:00"

    monkeypatch.setattr(pipeline, "time", FakeTime)
    report = {"steps": [], "_last_step_mono": 100.0}

    pipeline._step(report, "first", value=1)
    pipeline._step(report, "second", value=2)

    assert report["steps"][0]["step"] == "first"
    assert report["steps"][0]["elapsed_sec"] == 1.25
    assert report["steps"][1]["step"] == "second"
    assert report["steps"][1]["elapsed_sec"] == 2.5


def test_dump_report_does_not_overwrite_last_step_elapsed(tmp_path):
    target = tmp_path / "report.json"
    report = {
        "started_at": "2026-01-01 00:00:00",
        "finished_at": "2026-01-01 00:10:00",
        "steps": [{"step": "verify", "elapsed_sec": 1.0}],
        "_last_step_mono": 123.0,
    }

    pipeline.dump_report(report, target)
    saved = json.loads(target.read_text(encoding="utf-8"))

    assert saved["steps"][-1]["elapsed_sec"] == 1.0
    assert "_last_step_mono" not in saved


def test_file_id_concurrency_defaults_and_env(monkeypatch):
    monkeypatch.delenv("PDD_FILE_ID_CONCURRENCY", raising=False)
    # 2026-12-16 生产日志：2 并发 + 3s 全部 40002，默认先退回串行路径。
    assert file_id_registry.resolve_file_id_concurrency() == 1
    monkeypatch.setenv("PDD_FILE_ID_CONCURRENCY", "3")
    assert file_id_registry.resolve_file_id_concurrency() == 3
    monkeypatch.setenv("PDD_FILE_ID_CONCURRENCY", "99")
    assert file_id_registry.resolve_file_id_concurrency() == 4
    monkeypatch.delenv("PDD_FILE_ID_MIN_INTERVAL_MS", raising=False)
    monkeypatch.delenv("PDD_REQUEST_DELAY_MIN_MS", raising=False)
    assert file_id_registry.resolve_file_id_interval_ms() == 6000


def test_file_id_pool_uses_independent_sessions_and_preserves_order(monkeypatch):
    base = _base_client()
    lock = threading.Lock()
    active = [0]
    peak = [0]
    seen = []
    gate_attached = []

    ids = {
        "https://pfs.pinduoduo.com/1.jpg": 1001,
        "https://pfs.pinduoduo.com/2.jpg": 1002,
        "https://pfs.pinduoduo.com/3.jpg": 1003,
    }

    def fake_create_file_id(self, url, **_kwargs):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            seen.append(
                {
                    "url": url,
                    "session_obj": self.client.session,
                    "client_obj": self.client,
                    "cookies": list(self.client.session.cookies),
                    "anti": self.client._anti_content,
                    "retry_backoff": tuple(self.client.retry_backoff_ms),
                }
            )
            gate_attached.append(getattr(base, "_request_gate", None) is not None)
        try:
            time.sleep(0.05)
            if url.endswith("bad.jpg"):
                raise GalerieError("rate limited", code=54001, body={})
            return ids[url]
        finally:
            with lock:
                active[0] -= 1

    monkeypatch.setattr(file_id_registry.PddGalerie, "create_file_id", fake_create_file_id)
    job = file_id_registry.FileIdRegistrationJob(
        [
            "https://pfs.pinduoduo.com/1.jpg",
            "https://pfs.pinduoduo.com/2.jpg",
            "https://pfs.pinduoduo.com/1.jpg",
            "https://pfs.pinduoduo.com/bad.jpg",
            "https://pfs.pinduoduo.com/3.jpg",
        ],
        base,
        concurrency=2,
        min_interval_ms=0,
    )

    result = job.start().wait()

    assert result.requested == 5
    assert result.unique == 4
    assert result.concurrency == 2
    assert list(result.file_ids) == [
        "https://pfs.pinduoduo.com/1.jpg",
        "https://pfs.pinduoduo.com/2.jpg",
        "https://pfs.pinduoduo.com/3.jpg",
    ]
    assert result.file_ids["https://pfs.pinduoduo.com/2.jpg"] == 1002
    assert len(result.failures) == 1
    assert result.failures[0]["url"].endswith("bad.jpg")
    assert str(result.failures[0]["error_code"]) == "54001"
    # 去重后只应真正请求 4 次。
    assert len(seen) == 4
    assert peak[0] <= 2
    assert peak[0] >= 2
    # 每个任务都是独立 Session，且 Cookie / anti-content 已拷贝。
    assert len({id(item["session_obj"]) for item in seen}) == 4
    assert len({id(item["client_obj"]) for item in seen}) == 4
    assert all(item["session_obj"] is not base.session for item in seen)
    assert all(item["client_obj"] is not base for item in seen)
    assert all(item["cookies"] for item in seen)
    assert all(item["anti"] == "anti-value" for item in seen)
    # 工作线程关闭客户端内部 4 次重试，避免 40002 被每个线程各自放大。
    assert all(item["retry_backoff"] == () for item in seen)
    # 登记期间主客户端挂上同一个节拍闸门；wait 结束后恢复原状。
    assert gate_attached and all(gate_attached)
    assert getattr(base, "_request_gate", None) is None


def test_file_id_pool_aborts_after_repeated_rate_limit(monkeypatch):
    """生产日志 17×40002 的防回归：连续 40002 应快速熔断，不能再耗 4 分钟。"""
    urls = [f"https://pfs.pinduoduo.com/{i}.jpg" for i in range(6)]
    calls = []
    lock = threading.Lock()

    def fake_create_file_id(self, url, **_kwargs):
        with lock:
            calls.append(url)
        time.sleep(0.02)
        raise GalerieError("操作太过频繁", code=40002, body={})

    monkeypatch.setattr(file_id_registry.PddGalerie, "create_file_id", fake_create_file_id)
    job = file_id_registry.FileIdRegistrationJob(
        urls, _base_client(), concurrency=2, min_interval_ms=0
    )
    result = job.start().wait()

    assert result.aborted is True
    assert "40002" in (result.abort_reason or "")
    # 两路各自的首个请求会并行，之后应立即停止，不能把 6 个 URL 全试一遍。
    assert 2 <= len(calls) <= 3
    assert len(result.failures) == 6
    assert sum(
        1 for item in result.failures if item["error_code"] == "RATE_LIMIT_ABORTED"
    ) >= 3


def test_pipeline_starts_file_id_pool_before_create_new(monkeypatch):
    monkeypatch.setenv("PDD_FILE_ID_CONCURRENCY", "2")
    monkeypatch.setenv("PDD_FILE_ID_ENABLED", "1")
    monkeypatch.setenv("PDD_FILE_ID_MIN_INTERVAL_MS", "0")
    events = []
    started = threading.Event()
    lock = threading.Lock()
    ids = {
        "https://pfs.pinduoduo.com/1.jpg": 2001,
        "https://pfs.pinduoduo.com/2.jpg": 2002,
    }

    def fake_create_file_id(self, url, **_kwargs):
        with lock:
            events.append(("file_id_start", url))
        started.set()
        time.sleep(0.04)
        with lock:
            events.append(("file_id_end", url))
        return ids[url]

    monkeypatch.setattr(file_id_registry.PddGalerie, "create_file_id", fake_create_file_id)

    def fake_create_goods(_cli):
        with lock:
            events.append(("create_new_start", None))
        # 如果登记池没有在上传后启动，这里会等超时。
        assert started.wait(2.0)
        time.sleep(0.04)
        with lock:
            events.append(("create_new_end", None))
        return SimpleNamespace(goods_id=123, goods_commit_id="456")

    captured = {}

    class FakeDraft:
        goods_id = 123
        goods_commit_id = "456"
        goods_name = "测试商品"
        decoration_detail = []
        cat_id = 15390

    def fake_build_draft(task, **kwargs):
        captured.update(kwargs)
        return FakeDraft()

    monkeypatch.setattr(pipeline, "build_draft_from_task_params", fake_build_draft)
    monkeypatch.setattr(pipeline, "build_body", lambda draft: {})
    monkeypatch.setattr(pipeline, "resolve_image_urls", lambda *a, **k: [
        "https://pfs.pinduoduo.com/a.jpg",
        "https://pfs.pinduoduo.com/1.jpg",
        "https://pfs.pinduoduo.com/2.jpg",
    ])

    class FakeCommit:
        def __init__(self, _client):
            pass

        def save_body(self, _body):
            return {"result": True}

    client = _base_client()
    task = {
        "商品标题": "测试商品",
        "主图": ["https://pfs.pinduoduo.com/a.jpg"],
        "详情图": [
            "https://pfs.pinduoduo.com/1.jpg",
            "https://pfs.pinduoduo.com/2.jpg",
        ],
        "售价": 100,
    }
    options = pipeline.PublishOptions(do_submit=False, verify=False, retries=0)

    report = pipeline.publish_from_task_params(
        task,
        client=client,
        options=options,
        commit=FakeCommit(client),
        create_fn=fake_create_goods,
    )

    assert report["ok"] is True
    assert captured["detail_file_ids"] == ids
    assert all("elapsed_sec" in item for item in report["steps"])
    step_names = [item["step"] for item in report["steps"]]
    assert step_names.index("upload_images") < step_names.index("file_id_registration")
    file_id_step = next(item for item in report["steps"] if item["step"] == "file_id_registration")
    assert file_id_step["registered"] == 2
    assert file_id_step["failed"] == 0
    assert file_id_step["concurrency"] == 2
    assert file_id_step["duration_sec"] >= 0
    # create_new 等到登记线程真正启动后才结束，证明两者是重叠执行的。
    assert any(evt == "create_new_start" for evt, _ in events)
    assert any(evt == "file_id_start" for evt, _ in events)
