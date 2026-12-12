"""TaskHub Docker 宿主机更新代理。

Server 只下发批次、动作和提交。宿主机按本地指定的仓库和 Compose 项目执行，
用 Git 祖先关系校验发布目标，使用目标提交的归档构建镜像。命令及反馈落盘，
允许容器重建时网关暂时离线，也避免宿主机重启后重复应用同一命令。
部署和回滚沿用宿主机选择的 Compose 配置，可同时使用数据服务和 MeshCentral 覆盖文件。更新只重建 Server 和 Web。
"""

# argparse：解析宿主机固定参数，控制接口不能传入路径或命令。
import argparse
# contextlib：把整个轮询循环放在互斥锁的生命周期内。
from contextlib import contextmanager
# dataclasses：描述已校验的控制命令，构建后可比较命令是否仍有效。
from dataclasses import dataclass
# http.client：捕获容器重建时连接断开造成的响应截断。
from http.client import HTTPException
# ipaddress：将 Compose 发布端口绑定的地址转换为宿主机直连地址。
from ipaddress import ip_address
# json：编码控制轮询数据和宿主机的命令记录。
import json
# os / pathlib：传递受控进程环境，读写固定路径和原子替换命令记录。
import os
from pathlib import Path
# re：限制命令、项目名和 Git 提交的格式。
import re
# subprocess：用参数列表调用 Git 和 Docker，不从网关拼接 Shell 命令。
import subprocess
# sys：启动失败和阶段信息走 stderr，日志不输出子进程的原始诊断。
import sys
# tarfile / tempfile：在宿主机私有目录解开 Git 归档，形成干净的构建目录。
import tarfile
from tempfile import NamedTemporaryFile, TemporaryDirectory
# time：按固定间隔轮询，使用单调时钟判断健康验证是否超时。
import time
# urllib.request：在宿主机直连网关，避免代理或重定向转发更新身份。
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


REVISION = re.compile(r"[0-9a-f]{40}")
COMMAND_ID = re.compile(r"[0-9a-f]{32}")
IMAGE_ID = re.compile(r"sha256:([0-9a-f]{64})")


class StageError(RuntimeError):
    """可写入宿主机日志和维护批次的诊断，内容仅使用预设的阶段说明。"""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class _Command:
    batch: str
    command_id: str
    action: str
    target: str
    version: str

    @classmethod
    def parse(cls, body):
        fields = [body.get(key) for key in ("batch", "command_id", "action", "target", "version")]
        if not all(isinstance(value, str) for value in fields):
            raise StageError("网关返回的更新命令字段不完整")
        command = cls(*fields)
        if (
            not COMMAND_ID.fullmatch(command.batch)
            or not COMMAND_ID.fullmatch(command.command_id)
            or command.action not in {"prepare", "apply"}
            or (command.action == "apply" and not command.target)
            or (command.target and not REVISION.fullmatch(command.target))
            or (command.version and not REVISION.fullmatch(command.version))
        ):
            raise StageError("网关返回的更新命令格式无效")
        return command


@contextmanager
def _exclusive_runner(state_dir):
    """由操作系统持有互斥锁，进程崩溃后可由服务管理器重启。"""
    with (state_dir / "runner.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                # msvcrt：Windows 按字节加锁，所有代理实例锁定同一个字节。
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                # fcntl：Unix 文件描述符关闭时自动释放 flock。
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise StageError("已有宿主机代理占用这个状态目录") from exc
        yield


def _replace_text(path, text):
    """同目录临时文件先完整写入，再原子替换，重启时不会读取半条记录。"""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        except OSError:
            output.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class _Journal:
    def __init__(self, state_dir):
        self.path = state_dir / "commands.json"
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.data = {"commands": {}, "pending": None}
        except (UnicodeError, ValueError) as exc:
            raise StageError("宿主机命令记录损坏，请先在本机检查维护批次") from exc
        if (
            not isinstance(self.data, dict)
            or not isinstance(self.data.get("commands"), dict)
            or "pending" not in self.data
            or (self.data["pending"] is not None and (
                not isinstance(self.data["pending"], str) or self.data["pending"] not in self.data["commands"]
            ))
        ):
            raise StageError("宿主机命令记录格式无效，请先在本机检查维护批次")

    def _save(self):
        _replace_text(self.path, json.dumps(self.data, ensure_ascii=False))

    def feedback(self):
        return self.data["commands"].get(self.data["pending"], {})

    def acknowledged(self):
        if self.data["pending"] is not None:
            self.data["pending"] = None
            self._save()

    def claim(self, command):
        self.data["pending"] = command.command_id
        attempts = self.data["commands"]
        if command.command_id in attempts:
            self._save()
            return False
        # 先记下保守的中断反馈，再执行构建。进程中断时恢复该反馈，等待一个新命令重试。
        self.complete(command, target=command.target, error="宿主机代理在操作中断，请检查容器状态后重试")
        return True

    def complete(self, command, *, target="", error=""):
        self.data["commands"][command.command_id] = {
            "batch": command.batch,
            "command_id": command.command_id,
            "report": "prepared" if command.action == "prepare" else "deployed",
            "target": target,
            "error": error,
        }
        self._save()


def _run(args, stage, *, cwd, timeout=30, env=None, capture=True, accepted=(0,)):
    """只向控制端报告阶段和进程状态，子进程输出可能包含环境配置。"""
    try:
        result = subprocess.run(
            args, cwd=cwd, env=env, timeout=timeout, check=False,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        raise StageError(f"{stage}超时") from exc
    except OSError as exc:
        raise StageError(f"{stage}无法启动") from exc
    if result.returncode not in accepted:
        raise StageError(f"{stage}失败（退出码 {result.returncode}）")
    return result


def _is_ssh_origin(remote):
    # Git 支持 ssh:// 和 scp 两种 SSH 地址。显式拒绝能转到别的传输方式的格式。
    return not re.match(r"^[A-Za-z]:[/\\]", remote) and bool(re.fullmatch(
        r"(?:ssh://(?:[\w.-]+@)?(?:[\w.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]+)?/"
        r"|(?:[\w.-]+@)?(?:[\w.-]+|\[[0-9A-Fa-f:]+\]):(?!:|//))\S+",
        remote,
    ))


class _Host:
    def __init__(self, repo, env_file, project_name, state_dir, *, compose_files):
        self.repo = repo
        self.env_file = env_file
        self.project = project_name
        self.state_dir = state_dir
        self.compose_files = compose_files
        self.git_env = {
            **os.environ,
            "GIT_ALLOW_PROTOCOL": "ssh",
            "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
        }
        self.http = build_opener(ProxyHandler({}), _NoRedirect())
        # Compose 自身解析引号、变量展开和环境优先级，避免 Python 读到和容器不同的密钥。
        output = self.compose(repo, ["config", "--environment"], "读取 Compose 环境").stdout
        settings = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        self.branch = settings.get("TASKHUB_UPDATE_BRANCH", "").strip() or "main"
        self.gateway_key = settings.get("TASKHUB_TOKEN", "").strip()
        self.update_key = settings.get("TASKHUB_UPDATE_DOCKER_KEY", "").strip()
        self.redis_network = None
        if "compose.existing-redis.yaml" in self.compose_files:
            # 与 Compose 中的 ${TASKHUB_REDIS_NETWORK:-redis-net} 对齐，空值也使用默认网络。
            self.redis_network = settings.get("TASKHUB_REDIS_NETWORK") or "redis-net"
        if not self.gateway_key or len(self.update_key) < 24:
            raise StageError("请设置网关令牌和至少 24 字符的 Docker 更新密钥")
        self.ref = "refs/heads/" + self.branch
        self.git(["check-ref-format", self.ref], "校验发布分支")
        try:
            address = ip_address((settings.get("TASKHUB_HTTP_BIND") or "127.0.0.1").strip("[]"))
            self.port = int(settings.get("TASKHUB_HTTP_PORT") or "18088")
            if not 0 < self.port <= 65535:
                raise ValueError
        except ValueError as exc:
            raise StageError("Compose 发布的 Web 地址或端口无效") from exc
        if address.is_unspecified:
            address = ip_address("::1" if address.version == 6 else "127.0.0.1")
        self.address = address
        host = f"[{address}]" if address.version == 6 else str(address)
        self.base_url = f"http://{host}:{self.port}"

    def git(self, args, stage, **kwargs):
        return _run(["git", *args], stage, cwd=self.repo, env=self.git_env, **kwargs)

    def compose(self, repo, args, stage, *, revision=None, **kwargs):
        command = ["docker", "compose", "--project-name", self.project, "--env-file", str(self.env_file)]
        for filename in self.compose_files:
            command.extend(("-f", str(repo / "deploy" / "docker" / filename)))
        env = None if revision is None else {**os.environ, "TASKHUB_BUILD_REVISION": revision}
        return _run([*command, *args], stage, cwd=repo, env=env, **kwargs)

    def _http_json(self, request, stage):
        try:
            with self.http.open(request, timeout=8) as response:
                body = json.loads(response.read(65537))
        except (OSError, ValueError, HTTPException) as exc:
            raise StageError(f"{stage}失败") from exc
        if not isinstance(body, dict):
            raise StageError(f"{stage}返回格式无效")
        return body

    def poll(self, feedback):
        request = Request(
            self.base_url + "/api/managed-update/docker/poll",
            data=json.dumps(feedback, ensure_ascii=False).encode(),
            headers={
                "Content-Type": "application/json",
                "X-Auth-Token": self.gateway_key,
                "X-Update-Key": self.update_key,
            },
            method="POST",
        )
        body = self._http_json(request, "Docker 更新控制口轮询")
        return _Command.parse(body) if body else None

    def _ancestor(self, ancestor, descendant, failure):
        result = self.git(
            ["merge-base", "--is-ancestor", ancestor, descendant],
            "检查 Git 提交历史", accepted=(0, 1, 128),
        )
        if result.returncode:
            raise StageError(failure)

    def target(self, command):
        if command.action == "prepare":
            self._check_stack()
        if Path(self.git(["rev-parse", "--show-toplevel"], "检查宿主机仓库").stdout.strip()).resolve() != self.repo:
            raise StageError("宿主机仓库路径必须指向 Git 根目录")
        if self.git(["status", "--porcelain=v1", "--untracked-files=all"], "检查宿主机工作区").stdout:
            raise StageError("宿主机部署仓库有未提交改动，请处理后重试")
        remote = self.git(["remote", "get-url", "origin"], "检查 origin").stdout.strip()
        if not _is_ssh_origin(remote):
            raise StageError("origin 必须使用 SSH 地址")
        remote_ref = "refs/remotes/origin/" + self.branch
        self.git(
            ["fetch", "--no-tags", "--no-recurse-submodules", "origin", f"{self.ref}:{remote_ref}"],
            "通过 SSH 拉取发布分支", timeout=90, capture=False,
        )
        tip = self.git(["rev-parse", "--verify", remote_ref + "^{commit}"], "解析发布分支").stdout.strip()
        target = command.target or tip
        if not REVISION.fullmatch(tip) or not REVISION.fullmatch(target):
            raise StageError("发布分支或目标的 Git 提交标识无效")
        self._ancestor(target, tip, "指定提交不属于 origin 发布分支")
        self._ancestor("HEAD", target, "指定提交无法从宿主机部署仓库快进")
        if command.version:
            self._ancestor(command.version, target, "指定提交无法从 Server 当前镜像版本快进")
        return target

    def _check_stack(self):
        """确认请求来自本机指定 Compose 项目，预检失败时 Worker 无须进入版本更新。"""
        published = self.compose(self.repo, ["port", "web", "80"], "检查当前 Web 发布端口").stdout.strip()
        bind, _, port = published.rpartition(":")
        try:
            address = ip_address(bind.strip("[]"))
            matches = int(port) == self.port and (
                address == self.address or (address.is_unspecified and address.version == self.address.version)
            )
        except ValueError:
            matches = False
        if not matches:
            raise StageError("当前 Compose 项目的 Web 发布端口与宿主机轮询地址不一致")
        ids = {}
        for service in ("server", "web"):
            containers = self.compose(
                self.repo, ["ps", "-q", service], f"检查当前 Compose 项目的 {service} 容器",
            ).stdout.split()
            if len(containers) != 1 or not re.fullmatch(r"[0-9a-f]{12,64}", containers[0]):
                raise StageError(f"当前 Compose 项目必须包含一个运行中的 {service} 容器")
            ids[service] = containers[0]
        if self.redis_network:
            # Compose 重建 Server 时需要外部网络已存在。Redis 进程故障仍由应用层回退到数据库轮询。
            _run(
                ["docker", "network", "inspect", "--", self.redis_network],
                "检查 Compose 使用的外部 Redis 网络", cwd=self.repo, capture=False,
            )
        return ids

    def _save_rollback(self, command):
        """在构建前保留两个正在运行的镜像，以及该版本的 Compose 配置。"""
        containers = self._check_stack()
        bundle = self.state_dir / f"rollback-{command.batch}"
        images = bundle / "images.yaml"
        # 同一批次重试时保留首次部署前的镜像，避免把待修复的镜像当成回滚版本。
        if images.is_file():
            return
        tags = {}
        for service, container in containers.items():
            image = _run(
                ["docker", "inspect", "--format", "{{.Image}}", container],
                f"读取当前 {service} 镜像", cwd=self.repo,
            ).stdout.strip()
            match = IMAGE_ID.fullmatch(image)
            if not match:
                raise StageError(f"当前 {service} 镜像标识无效")
            tags[service] = (image, f"local/taskhub-update-rollback-{service}:{match[1]}")
        bundle.mkdir(exist_ok=True)
        revision = command.version or "HEAD"
        filenames = list(self.compose_files)
        if "compose.data.yaml" in filenames:
            # extends 通过相对路径读兄弟文件。旧版本把服务写在同一文件中，Git 树允许这两项缺席。
            siblings = self.git(
                ["ls-tree", "--name-only", f"{revision}:deploy/docker", "--",
                 "compose.mysql.yaml", "compose.redis.yaml"],
                "检查部署前的数据服务 Compose 文件",
            ).stdout.splitlines()
            filenames.extend(siblings)
        for filename in filenames:
            source = f"{revision}:deploy/docker/{filename}"
            contents = self.git(["show", source], "读取部署前的 Compose 配置").stdout
            _replace_text(bundle / filename, contents)
        config = ["services:"]
        for service, (image, tag) in tags.items():
            _run(["docker", "image", "tag", image, tag], f"保留先前的 {service} 镜像", cwd=self.repo)
            config.extend((f"  {service}:", f'    image: "{tag}"'))
        _replace_text(images, "\n".join(config) + "\n")

    def _verify_runtime(self, target):
        deadline = time.monotonic() + 15
        while True:
            try:
                health = self._http_json(Request(self.base_url + "/health"), "查询安装后的 Web 健康接口")
                if health.get("ok") is True and health.get("revision") == target:
                    return
            except StageError:
                pass
            if time.monotonic() >= deadline:
                raise StageError("部署后经 Web 查询的 Server 镜像版本与目标不一致或不可用")
            time.sleep(1)

    def apply(self, command, target):
        self._save_rollback(command)
        with TemporaryDirectory(prefix="build-", dir=self.state_dir) as temporary:
            archive = Path(temporary) / "source.tar"
            checkout = Path(temporary) / "checkout"
            checkout.mkdir()
            self.git(
                ["archive", "--format=tar", f"--output={archive}", target],
                "导出目标提交", timeout=45, capture=False,
            )
            # data 过滤器检查归档路径与符号链接，限制解包内容写入构建目录。
            with tarfile.open(archive) as source:
                source.extractall(checkout, filter="data")
            self.compose(
                checkout, ["build", "server", "web"], "构建 Server 和 Web 镜像",
                revision=target, timeout=1320, capture=False,
            )
            if self.poll({}) != command:
                raise StageError("构建结束时更新命令已失效，请检查批次状态")
            # 显式指定应用服务并用 --no-deps，保留数据服务、MeshCentral 和持久卷。
            # --wait 等待 Server 和 Web 都通过健康检查，再核对实际运行的提交。
            self.compose(
                checkout, ["up", "-d", "--no-build", "--pull", "never", "--no-deps", "--force-recreate",
                           "--wait", "--wait-timeout", "120", "server", "web"],
                "重建容器并等待 Server 和 Web 健康", revision=target, timeout=150, capture=False,
            )
            self._verify_runtime(target)


def _cycle(host, journal):
    command = host.poll(journal.feedback())
    journal.acknowledged()
    if command is None or not journal.claim(command):
        return
    target = command.target
    try:
        target = host.target(command)
        if command.action == "apply":
            host.apply(command, target)
    except (StageError, OSError, tarfile.TarError) as exc:
        error = str(exc) if isinstance(exc, StageError) else "宿主机文件操作失败，请检查本机部署和状态目录"
        journal.complete(command, target=target, error=error)
        print(f"批次 {command.batch} {command.action} 失败：{error}", file=sys.stderr, flush=True)
    else:
        journal.complete(command, target=target)
        print(f"批次 {command.batch} {command.action} 完成：{target}", file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path, help="部署仓库的绝对路径")
    parser.add_argument("--env-file", required=True, type=Path, help="仓库外 Compose 配置文件的绝对路径")
    parser.add_argument("--project-name", required=True, help="现有 Compose 项目名")
    parser.add_argument("--state-dir", required=True, type=Path, help="仓库外的宿主机状态目录")
    redis_mode = parser.add_mutually_exclusive_group()
    redis_mode.add_argument("--with-data", action="store_true", help="部署使用了 compose.data.yaml 时启用")
    redis_mode.add_argument("--with-existing-redis", action="store_true", help="部署使用了 compose.existing-redis.yaml 时启用")
    redis_mode.add_argument("--with-redis", action="store_true", help="部署使用了 compose.redis.yaml 时启用")
    parser.add_argument("--with-mysql", action="store_true", help="部署使用了 compose.mysql.yaml 时启用")
    parser.add_argument("--with-meshcentral", action="store_true", help="部署使用了 compose.meshcentral.yaml 时启用")
    args = parser.parse_args()
    if args.with_data and args.with_mysql:
        parser.error("--with-data 已包含 MySQL，不能同时使用 --with-mysql")
    # 从基础配置到覆盖配置的顺序与手动 Compose 命令一致，预检和构建共用该列表。
    compose_files = ["compose.yaml"]
    if args.with_data:
        compose_files.append("compose.data.yaml")
    if args.with_mysql:
        compose_files.append("compose.mysql.yaml")
    if args.with_redis:
        compose_files.append("compose.redis.yaml")
    if args.with_existing_redis:
        compose_files.append("compose.existing-redis.yaml")
    if args.with_meshcentral:
        # MeshCentral 独立于数据服务模式，沿用手动部署顺序，在数据覆盖文件之后加载。
        compose_files.append("compose.meshcentral.yaml")
    try:
        if not all(path.is_absolute() for path in (args.repo, args.env_file, args.state_dir)):
            raise StageError("仓库、Compose 配置和状态目录须使用绝对路径")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.project_name):
            raise StageError("Compose 项目名格式无效")
        repo = args.repo.resolve(strict=True)
        env_file = args.env_file.resolve(strict=True)
        state_dir = args.state_dir.resolve()
        if env_file.is_relative_to(repo) or state_dir.is_relative_to(repo):
            raise StageError("Compose 配置和宿主机状态目录须在部署仓库外")
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _exclusive_runner(state_dir):
            host = _Host(repo, env_file, args.project_name, state_dir, compose_files=compose_files)
            journal = _Journal(state_dir)
            last_error = ""
            while True:
                try:
                    _cycle(host, journal)
                except StageError as exc:
                    if str(exc) != last_error:
                        print(str(exc), file=sys.stderr, flush=True)
                    last_error = str(exc)
                else:
                    last_error = ""
                time.sleep(3 if journal.feedback() else 10)
    except KeyboardInterrupt:
        return 0
    except (StageError, OSError) as exc:
        # 非零退出让服务管理器能报告启动或状态文件故障。
        print(str(exc) if isinstance(exc, StageError) else "无法访问宿主机部署或状态文件", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
