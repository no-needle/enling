"""模拟主备网关故障，确保重试不会重放已发出的领单请求。"""

# pytest 提供临时环境变量和异常断言，测试不访问真实网关。
import pytest

from scheduler import worker


@pytest.fixture
def gateway(monkeypatch):
    calls, sleeps = [], []
    monkeypatch.setenv("TASKHUB_FALLBACK_URL", "https://backup.example")
    monkeypatch.setattr(worker.time, "sleep", sleeps.append)

    def request(self, method, path, **kwargs):
        calls.append(self.base_url)
        raise worker.TaskHubError("连不上网关")

    monkeypatch.setattr(worker.TaskHubClient, "_call", request)
    return worker._worker_gateway(base_url="http://local"), calls, sleeps


@pytest.mark.parametrize("path", ["/dispatch/renew", "/dispatch/ack"])
def test_gateway_backoff(gateway, path):
    hub, calls, sleeps = gateway
    with pytest.raises(worker.TaskHubError):
        if path.endswith("ack"):
            hub._call_with_retry("POST", path, body={})
        else:
            hub.renew_dispatch_lease("task", "run")
    assert calls == ["http://local", "https://backup.example"] * 2
    assert sleeps == [2, 5, 10]


def test_take_switches_on_next_poll_only(gateway):
    hub, calls, sleeps = gateway
    for count in (1, 2):
        with pytest.raises(worker.TaskHubError):
            hub.take_dispatch_task("box")
        assert len(calls) == count
    assert calls == ["http://local", "https://backup.example"] and not sleeps


def test_gateway_denial_stops(gateway, monkeypatch):
    hub, _, sleeps = gateway

    def denied(*args, **kwargs):
        raise worker.TaskHubError("网关 HTTP 403")

    monkeypatch.setattr(worker.TaskHubClient, "_call", denied)
    with pytest.raises(worker.TaskHubError, match="403"):
        hub.renew_dispatch_lease("task", "run")
    assert not sleeps


def test_renew_recovers_on_backup(gateway, monkeypatch):
    # 核对备用线路使用同一次执行的租约，同时下一次请求仍优先走内网。
    hub, calls, sleeps = gateway

    def request(self, method, path, **kwargs):
        calls.append(self.base_url)
        assert kwargs["body"] == {"task_id": "task", "run_id": "run"}
        if len(calls) == 1:
            raise worker.TaskHubError("连不上网关")
        return {"renewed": True}

    monkeypatch.setattr(worker.TaskHubClient, "_call", request)
    for _ in range(2):
        assert hub.renew_dispatch_lease("task", "run")["renewed"]
    assert calls == ["http://local", "https://backup.example", "http://local"]
    assert sleeps == [2]
