"""覆盖宿主机更新的断线恢复、Git 归档和部署验证，测试不连接远程网关。"""

# pathlib / subprocess：创建测试专用 Git 提交，核验构建上下文只含该提交的文件。
from pathlib import Path
import subprocess
# types / unittest.mock：模拟故障和 Docker 输出，不启动容器。
from types import SimpleNamespace
from unittest.mock import Mock

# pytest：用 tmp_path 隔离测试持久状态，用 monkeypatch 替换外部调用。
import pytest

from deploy.docker import update_host


def _command(command_id="a" * 32):
    return update_host._Command("b" * 32, command_id, "apply", "3" * 40, "2" * 40)


def test_feedback_survives_network_outage_and_deduplicates_after_restart(tmp_path):
    first, second = _command(), _command("c" * 32)
    host = Mock()
    host.poll.side_effect = [first, update_host.StageError("网关连接失败"), first, second, None]
    host.target.return_value = first.target
    host.apply.side_effect = [update_host.StageError("构建失败"), None]
    journal = update_host._Journal(tmp_path)
    update_host._cycle(host, journal)
    with pytest.raises(update_host.StageError, match="网关连接失败"):
        update_host._cycle(host, journal)

    journal = update_host._Journal(tmp_path)
    report = journal.feedback().copy()
    update_host._cycle(host, journal)
    assert report["error"] == "构建失败" and journal.feedback() == report
    assert host.apply.call_count == 1

    update_host._cycle(host, journal)
    assert journal.feedback()["error"] == ""
    assert journal.feedback()["command_id"] == second.command_id
    assert host.apply.call_count == 2
    update_host._cycle(host, journal)
    assert journal.feedback() == {}


def test_interrupted_command_is_deduplicated_after_restart(tmp_path):
    command = _command()
    assert update_host._Journal(tmp_path).claim(command)
    recovered = update_host._Journal(tmp_path)
    assert "中断" in recovered.feedback()["error"]
    assert not recovered.claim(command)


def test_second_runner_cannot_use_same_state(tmp_path):
    with update_host._exclusive_runner(tmp_path):
        with pytest.raises(update_host.StageError, match="已有宿主机代理"):
            with update_host._exclusive_runner(tmp_path):
                pytest.fail("第二个代理不应取得锁")
    with update_host._exclusive_runner(tmp_path):
        pass


def test_failed_process_does_not_report_credentials(tmp_path, monkeypatch):
    spawn = Mock(return_value=SimpleNamespace(returncode=128, stdout="password=fake-secret"))
    monkeypatch.setattr(update_host.subprocess, "run", spawn)
    with pytest.raises(update_host.StageError, match=r"拉取发布分支失败（退出码 128）") as error:
        update_host._run(["git", "fetch"], "拉取发布分支", cwd=tmp_path, capture=False)
    assert "fake-secret" not in str(error.value)
    assert spawn.call_args.kwargs["stderr"] == subprocess.DEVNULL
    assert spawn.call_args.kwargs["stdout"] == subprocess.DEVNULL


@pytest.mark.parametrize("remote", ["https://example.com/a.git", "C:/deploy/git", "ext::fake", "file:///tmp/git"])
def test_origin_requires_ssh(remote):
    assert not update_host._is_ssh_origin(remote)
    assert update_host._is_ssh_origin("git@example.com:a.git")
    assert update_host._is_ssh_origin("ssh://git@[::1]:2222/a.git")


def test_prepare_checks_project_before_fetching():
    host = object.__new__(update_host._Host)
    host._check_stack = Mock(side_effect=update_host.StageError("Compose 项目不符"))
    host.git = Mock()
    command = update_host._Command("b" * 32, "a" * 32, "prepare", "", "2" * 40)
    with pytest.raises(update_host.StageError, match="Compose 项目不符"):
        host.target(command)
    host.git.assert_not_called()


def test_apply_builds_archived_target_and_waits_for_both_services(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    (repo / "source.txt").write_text("committed", encoding="utf-8")
    git("add", "source.txt")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--no-gpg-sign", "-qm", "test")
    target = git("rev-parse", "HEAD")
    (repo / "source.txt").write_text("modified", encoding="utf-8")
    (repo / "secret.env").write_text("local only", encoding="utf-8")
    command = update_host._Command("b" * 32, "a" * 32, "apply", target, "")
    host = object.__new__(update_host._Host)
    host.repo = repo
    host.state_dir = tmp_path
    host.git_env = None
    host._save_rollback = Mock()
    host.poll = Mock(return_value=command)
    host._verify_runtime = Mock()

    def compose(checkout: Path, args, stage, *, revision, **kwargs):
        assert (checkout / "source.txt").read_text(encoding="utf-8") == "committed"
        assert not (checkout / "secret.env").exists()
        assert revision == target

    host.compose = Mock(side_effect=compose)
    host.apply(command, target)
    build, up = [call.args[1] for call in host.compose.call_args_list]
    assert build == ["build", "server", "web"]
    assert {"--wait", "--no-deps", "--force-recreate"} <= set(up)
    assert up[-2:] == ["server", "web"]
    host._verify_runtime.assert_called_once_with(target)


def test_healthy_web_with_old_server_revision_is_incompatible(monkeypatch):
    host = object.__new__(update_host._Host)
    host.base_url = "http://127.0.0.1:18088"
    host._http_json = Mock(return_value={"ok": True, "revision": "2" * 40})
    monkeypatch.setattr(update_host.time, "monotonic", Mock(side_effect=[100, 116]))
    with pytest.raises(update_host.StageError, match="版本与目标不一致"):
        host._verify_runtime("3" * 40)
