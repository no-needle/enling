"""用真实 spawn 子进程相互等待，证明并行执行且不调用真实平台。"""

# Path 用临时标记文件让两个子进程确认对方已启动。
from pathlib import Path
# time 限制等待时间，串行回归时能自动失败。
import time
# 线程池和事件模拟同一 Worker 内两个监护线程争用浏览器。
from concurrent.futures import ThreadPoolExecutor
from threading import Event
# Mock 模拟网关和设备心跳，避免访问线上。
from unittest.mock import Mock

from scheduler import worker


def _probe(pipe, job, payload, gateway, task_id, run_id, log_path, packages):
    root = Path(payload["root"])
    (root / task_id).touch()
    deadline = time.monotonic() + 10
    while not (root / payload["peer"]).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    pipe.send((True, {"ok": (root / payload["peer"]).exists(), "run": run_id}))
    pipe.close()


def test_worker_runs_preparation_and_publish_together(tmp_path, monkeypatch):
    hub = Mock(base_url="local", token="")
    hub.take_dispatch_task.side_effect = [
        {"task_id": name, "job": job, "run_id": "run-" + name, "parallel_dispatch": True,
         "report_result": True, "payload": {"root": str(tmp_path), "peer": peer}}
        for name, peer, job in [("one", "two", "feishu_prepare_product"), ("two", "one", "doudian_publish")]
    ]
    hub.renew_dispatch_lease.return_value = {"renewed": True, "leased_until": "2099-01-01T00:00:00Z"}
    hub.ack_dispatch_task.return_value = {"status": "成功"}
    for name in ("UpdateAgent", "HeartbeatReporter", "ensure_run_log", "ensure_builtin_jobs_loaded"):
        monkeypatch.setattr(worker, name, Mock())
    monkeypatch.setattr(worker, "TaskLogSpool", Mock(return_value=None))
    monkeypatch.setattr(worker, "_execute_job_child", _probe)
    result = worker.run_worker(device_id="box", hub=hub, max_tasks=2)
    assert result["ok_count"] == result["processed"] == 2
    assert hub.take_dispatch_task.call_count == 2
    assert hub.ack_dispatch_task.call_count == 2
    for call in hub.ack_dispatch_task.call_args_list:
        assert call.kwargs["run_id"] == call.kwargs["result"]["run"] == "run-" + call.args[0]


def test_local_exclusion_keeps_other_apps_available():
    waiting, entered = Event(), Event()

    def second():
        with worker._local_slot("tmall_publish", "second", waiting.set):
            entered.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with worker._local_slot("doudian_publish", "first", Mock()):
            future = pool.submit(second)
            assert waiting.wait(3)
            assert not entered.is_set()
            with worker._local_slot("feishu_prepare_product", "third", Mock()):
                assert not entered.is_set()
            # 接口查询无需占用 Chrome；若错误地等待浏览器锁，首次续租时就让测试失败。
            with worker._local_slot("doudian_publish_check", "review", Mock(side_effect=AssertionError)):
                assert not entered.is_set()
        future.result(timeout=3)
        assert entered.is_set()
