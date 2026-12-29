"""隔离网关、Git 和计划任务，验证空闲 Worker 重启与反馈重试。"""

# unittest.mock 用调用记录验证上报顺序，并模拟一次网络断开。
from unittest.mock import Mock, call

# pytest 在测试结束后恢复本机环境变量和被替换的函数。
import pytest

from scheduler import __main__ as cli, managed_update, worker


@pytest.fixture
def update_agent(monkeypatch):
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEY", "test-key")
    monkeypatch.setenv("TASKHUB_UPDATE_RESTART_TASK", "Local Scheduler")
    monkeypatch.delenv("TASKHUB_UPDATE_RESTART_MODE", raising=False)
    local = Mock()
    local.running_commit.return_value = "a" * 40
    local.prepare.return_value = "b" * 40
    monkeypatch.setattr(managed_update, "deploy_local", local)
    agent = managed_update.UpdateAgent(Mock(base_url="local"), "worker")
    agent._request = Mock()
    return agent, local


def _command(action):
    return {
        "batch": "batch-one", "action": action, "target": "b" * 40,
        "config": {"path": "repo", "service": "ignored"},
    }


def test_supervisor_waits_for_restart_report_before_clean_exit(update_agent, monkeypatch):
    agent, local = update_agent
    monkeypatch.setenv("TASKHUB_UPDATE_RESTART_MODE", "supervisor")
    agent._request.side_effect = [_command("prepare"), _command("apply"), OSError("断线"), {}]
    agent.poll()
    with pytest.raises(OSError):
        agent.poll()
    assert agent.poll() is True
    assert agent._request.call_args_list == [
        call(), call(batch="batch-one", report="prepared", target="b" * 40),
        call(batch="batch-one", report="restarting"), call(batch="batch-one", report="restarting"),
    ]
    # 请求响应丢失时只补发回执，避免再次快进或触发同一个常驻计划任务。
    config = {"path": "repo", "service": "Local Scheduler"}
    local.prepare.assert_called_once_with(config, "b" * 40)
    local.apply.assert_called_once_with(config, "b" * 40)
    local.restart.assert_not_called()


def test_default_restart_task_runs_once_for_duplicate_apply(update_agent):
    agent, local = update_agent
    agent._request.side_effect = [_command("apply"), {}, _command("apply")]
    assert not agent.poll()
    assert not agent.poll()
    local.apply.assert_called_once()
    local.restart.assert_called_once_with({"path": "repo", "service": "Local Scheduler"})


def test_invalid_restart_response_is_retried_before_running_task(update_agent):
    agent, local = update_agent
    agent._request.side_effect = [_command("apply"), None, {}]
    with pytest.raises(RuntimeError, match="重启回执"):
        agent.poll()
    local.restart.assert_not_called()
    assert not agent.poll()
    local.apply.assert_called_once()
    local.restart.assert_called_once()


@pytest.mark.parametrize("mode", ["supervisor", "task"])
def test_cancelled_batch_does_not_restart_and_new_batch_still_runs(update_agent, monkeypatch, mode):
    agent, local = update_agent
    monkeypatch.setenv("TASKHUB_UPDATE_RESTART_MODE", mode)
    agent._request.side_effect = [
        _command("apply"), OSError("断线"), {"action": "discard"},
        {**_command("apply"), "batch": "batch-two"}, {},
    ]
    with pytest.raises(OSError):
        agent.poll()
    assert not agent.poll()
    assert not agent.restart_pending
    local.restart.assert_not_called()
    assert bool(agent.poll()) == (mode == "supervisor")
    assert local.apply.call_count == 2
    assert local.restart.call_count == (mode == "task")


def test_invalid_mode_fails_before_touching_repository(update_agent, monkeypatch):
    agent, local = update_agent
    monkeypatch.setenv("TASKHUB_UPDATE_RESTART_MODE", "supervisr")
    agent._request.return_value = _command("prepare")
    assert not agent.poll()
    assert "TASKHUB_UPDATE_RESTART_MODE" in agent.feedback["error"]
    local.prepare.assert_not_called()
    local.apply.assert_not_called()
    local.restart.assert_not_called()


def test_local_restart_failure_is_reported(update_agent):
    agent, local = update_agent
    local.restart.side_effect = RuntimeError("任务未获授权")
    agent._request.side_effect = [_command("apply"), {}, {}]
    assert not agent.poll()
    assert not agent.poll()
    agent._request.assert_called_with(batch="batch-one", error="任务未获授权")


def test_idle_worker_never_takes_new_jobs_during_restart_retry(update_agent, monkeypatch):
    agent, local = update_agent
    monkeypatch.setenv("TASKHUB_UPDATE_RESTART_MODE", "supervisor")
    agent._request.side_effect = [_command("apply"), OSError("断线"), {}]
    monkeypatch.setattr(worker, "UpdateAgent", Mock(return_value=agent))
    for name in ("HeartbeatReporter", "TaskLogSpool", "ensure_run_log", "ensure_builtin_jobs_loaded"):
        monkeypatch.setattr(worker, name, Mock())
    monkeypatch.setattr(worker.time, "sleep", Mock())
    agent.hub.take_dispatch_task.return_value = None
    result = worker.run_worker(device_id="worker", hub=agent.hub, exit_when_empty=True)
    assert result["restart_requested"] is True
    agent.hub.take_dispatch_task.assert_not_called()
    local.apply.assert_called_once()
    worker.HeartbeatReporter.return_value.stop.assert_called_once()
    worker.TaskLogSpool.return_value.close.assert_called_once()


def test_supervised_restart_is_not_a_crash_after_prior_job_failure(monkeypatch):
    monkeypatch.setattr(cli, "load_dotenv", Mock())
    monkeypatch.setattr(cli, "run_worker", Mock(return_value={"fail_count": 1, "restart_requested": True}))
    assert cli.main([]) == 0
    cli.run_worker.return_value = {"fail_count": 1}
    assert cli.main([]) == 1
