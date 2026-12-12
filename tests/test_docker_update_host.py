"""覆盖宿主机更新的断线恢复、Compose 拓扑、回滚和部署验证。

用测试专用 Git 仓库检查归档，模拟 Docker 与网关调用，避免改变运行中的项目。
"""

# subprocess：调用 Git 创建测试专用提交，核验构建上下文只含该提交的文件。
import subprocess
# types / unittest.mock：模拟故障和 Docker 输出，不启动容器。
from types import SimpleNamespace
from unittest.mock import Mock

# pytest：用 tmp_path 隔离测试持久状态，用 monkeypatch 替换外部调用。
import pytest

# update_host：从命令行入口验证覆盖文件顺序，并检查构建与回滚使用的配置。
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


@pytest.mark.parametrize("with_meshcentral", [False, True])
@pytest.mark.parametrize(
    ("flags", "overlays", "network_setting", "network"),
    [
        ([], [], "unused", None),
        (["--with-data"], ["compose.data.yaml"], "unused", None),
        (["--with-mysql"], ["compose.mysql.yaml"], "unused", None),
        (["--with-redis"], ["compose.redis.yaml"], "unused", None),
        (["--with-existing-redis"], ["compose.existing-redis.yaml"], "hub-net", "hub-net"),
        (["--with-mysql", "--with-existing-redis"], ["compose.mysql.yaml", "compose.existing-redis.yaml"], "", "redis-net"),
        (["--with-redis", "--with-mysql"], ["compose.mysql.yaml", "compose.redis.yaml"], "unused", None),
    ],
)
def test_cli_keeps_compose_topology_for_preflight_and_target(
    tmp_path, monkeypatch, flags, overlays, network_setting, network, with_meshcentral,
):
    repo = tmp_path / "repo"
    repo.mkdir()
    env_file = tmp_path / "compose.env"
    env_file.touch()
    state_dir = tmp_path / "state"
    checkout = tmp_path / "checkout"
    revision = "3" * 40
    if with_meshcentral:
        # 命令行开关可以先写，Compose 仍须在所有数据覆盖文件之后加载 MeshCentral。
        flags = ["--with-meshcentral", *flags]
        overlays = [*overlays, "compose.meshcentral.yaml"]
    monkeypatch.setattr(update_host.sys, "argv", [
        "update_host.py", "--repo", str(repo), "--env-file", str(env_file),
        "--project-name", "taskhub", "--state-dir", str(state_dir), *flags,
    ])

    def run(args, stage, **kwargs):
        if args[-2:] == ["config", "--environment"]:
            return SimpleNamespace(stdout=(
                f"TASKHUB_TOKEN=test-token\nTASKHUB_UPDATE_DOCKER_KEY={'a' * 24}\n"
                f"TASKHUB_REDIS_NETWORK={network_setting}\n"
            ))
        if args[-3:] == ["port", "web", "80"]:
            return SimpleNamespace(stdout="127.0.0.1:18088")
        if args[-3:-1] == ["ps", "-q"]:
            return SimpleNamespace(stdout="a" * 64)
        return SimpleNamespace(stdout="")

    def cycle(host, journal):
        host._check_stack()
        host.compose(checkout, ["build", "server", "web"], "构建目标镜像", revision=revision)
        raise KeyboardInterrupt

    runner = Mock(side_effect=run)
    monkeypatch.setattr(update_host, "_run", runner)
    monkeypatch.setattr(update_host, "_cycle", cycle)
    assert update_host.main() == 0

    compose_calls = [call for call in runner.call_args_list if call.args[0][:2] == ["docker", "compose"]]
    for call in compose_calls:
        root = call.kwargs["cwd"]
        args = call.args[0]
        files = [args[index + 1] for index, arg in enumerate(args) if arg == "-f"]
        assert files == [str(root / "deploy" / "docker" / file) for file in ("compose.yaml", *overlays)]
        assert args[2:6] == ["--project-name", "taskhub", "--env-file", str(env_file)]
    assert compose_calls[0].kwargs["cwd"] == repo
    assert compose_calls[-1].kwargs["cwd"] == checkout
    assert compose_calls[-1].kwargs["env"]["TASKHUB_BUILD_REVISION"] == revision

    network_calls = [call for call in runner.call_args_list if call.args[0][:2] == ["docker", "network"]]
    assert [call.args[0] for call in network_calls] == (
        [] if network is None else [["docker", "network", "inspect", "--", network]]
    )
    assert all(not call.kwargs["capture"] for call in network_calls)


@pytest.mark.parametrize("flags", [
    ("--with-data", "--with-mysql"),
    ("--with-data", "--with-redis"),
    ("--with-data", "--with-existing-redis"),
    ("--with-redis", "--with-existing-redis"),
])
def test_cli_rejects_conflicting_overlays(monkeypatch, flags):
    monkeypatch.setattr(update_host.sys, "argv", [
        "update_host.py", "--repo", ".", "--env-file", ".", "--project-name", "taskhub", "--state-dir", ".", *flags,
    ])
    with pytest.raises(SystemExit) as error:
        update_host.main()
    assert error.value.code == 2


@pytest.mark.parametrize("with_meshcentral", [False, True])
@pytest.mark.parametrize(("overlays", "siblings"), [
    ([], []),
    (["compose.data.yaml"], []),
    (["compose.data.yaml"], ["compose.mysql.yaml", "compose.redis.yaml"]),
    (["compose.mysql.yaml", "compose.existing-redis.yaml"], []),
])
def test_rollback_copies_compose_files_from_running_revision(tmp_path, monkeypatch, overlays, siblings, with_meshcentral):
    command = _command()
    host = object.__new__(update_host._Host)
    host.repo = tmp_path
    host.state_dir = tmp_path
    if with_meshcentral:
        overlays = [*overlays, "compose.meshcentral.yaml"]
    host.compose_files = ["compose.yaml", *overlays]
    host._check_stack = Mock(return_value={"server": "d" * 64, "web": "e" * 64})
    monkeypatch.setattr(update_host, "_run", Mock(return_value=SimpleNamespace(stdout="sha256:" + "f" * 64)))

    def git(args, stage):
        if args[0] == "ls-tree":
            assert args[2] == f"{command.version}:deploy/docker"
            assert args[-2:] == ["compose.mysql.yaml", "compose.redis.yaml"]
            return SimpleNamespace(stdout="\n".join(siblings))
        assert args[0] == "show"
        assert args[1].startswith(f"{command.version}:deploy/docker/")
        return SimpleNamespace(stdout=args[1] + "\n")

    host.git = Mock(side_effect=git)
    host._save_rollback(command)
    bundle = tmp_path / f"rollback-{command.batch}"
    assert {path.name for path in bundle.iterdir()} == {"images.yaml", "compose.yaml", *overlays, *siblings}
    for filename in ("compose.yaml", *overlays, *siblings):
        assert (bundle / filename).read_text(encoding="utf-8") == f"{command.version}:deploy/docker/{filename}\n"
    assert host.compose_files == ["compose.yaml", *overlays]


def test_apply_builds_archived_target_and_waits_for_both_services(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    (repo / "source.txt").write_text("committed", encoding="utf-8")
    docker_dir = repo / "deploy" / "docker"
    docker_dir.mkdir(parents=True)
    compose_files = ["compose.yaml", "compose.meshcentral.yaml"]
    for filename in compose_files:
        (docker_dir / filename).write_text("services: {}\n", encoding="utf-8")
    git("add", "source.txt", "deploy/docker")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--no-gpg-sign", "-qm", "test")
    target = git("rev-parse", "HEAD")
    (repo / "source.txt").write_text("modified", encoding="utf-8")
    (repo / "secret.env").write_text("local only", encoding="utf-8")
    command = update_host._Command("b" * 32, "a" * 32, "apply", target, "")
    host = object.__new__(update_host._Host)
    host.repo = repo
    host.state_dir = tmp_path
    host.env_file = tmp_path / "compose.env"
    host.project = "taskhub"
    host.compose_files = compose_files
    host.git_env = None
    host._save_rollback = Mock()
    host.poll = Mock(return_value=command)
    host._verify_runtime = Mock()

    run_on_host = update_host._run
    compose_actions = []

    def run(args, stage, **kwargs):
        # Git 归档实际执行。Docker 调用只检查归档目录及命令参数，避免操作宿主机容器。
        if args[:2] != ["docker", "compose"]:
            return run_on_host(args, stage, **kwargs)
        checkout = kwargs["cwd"]
        assert (checkout / "source.txt").read_text(encoding="utf-8") == "committed"
        assert not (checkout / "secret.env").exists()
        assert kwargs["env"]["TASKHUB_BUILD_REVISION"] == target
        base, meshcentral = (checkout / "deploy" / "docker" / filename for filename in compose_files)
        assert base.is_file() and meshcentral.is_file()
        assert args[6:10] == ["-f", str(base), "-f", str(meshcentral)]
        compose_actions.append(args[10:])
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(update_host, "_run", run)
    host.apply(command, target)
    build, up = compose_actions
    assert build == ["build", "server", "web"]
    assert up == [
        "up", "-d", "--no-build", "--pull", "never", "--no-deps", "--force-recreate",
        "--wait", "--wait-timeout", "120", "server", "web",
    ]
    host._verify_runtime.assert_called_once_with(target)


def test_healthy_web_with_old_server_revision_is_incompatible(monkeypatch):
    host = object.__new__(update_host._Host)
    host.base_url = "http://127.0.0.1:18088"
    host._http_json = Mock(return_value={"ok": True, "revision": "2" * 40})
    monkeypatch.setattr(update_host.time, "monotonic", Mock(side_effect=[100, 116]))
    with pytest.raises(update_host.StageError, match="版本与目标不一致"):
        host._verify_runtime("3" * 40)
