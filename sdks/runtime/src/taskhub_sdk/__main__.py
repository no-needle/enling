"""恩零运行命令入口。历史开发命令按需交给 ADK。"""

import argparse  # 解析设备安装、激活与执行命令。
import json  # 读取应用清单和本地任务文件。
from pathlib import Path  # 约束源文件和目标目录。
import sys  # 读取命令行参数并向错误流报告失败。

from .jobfile import JobFileError, load_job_file
from .installer import _activate, _activate_group, _install, _stage
from .runtime import _python, installed_versions
from .manifest import _identity, _resource_names


def __getattr__(name):
    """旧脚本按名称导入构建函数时再加载开发依赖。"""
    if name in {"_build", "_export", "_bundle", "_runtime_sources"}:
        from enling_adk import builder, bundle, exporter, validator
        return {"_build": builder._build, "_bundle": bundle._bundle,
                "_export": exporter._export, "_runtime_sources": validator._runtime_sources}[name]
    if name == "_debug":
        from enling_adk.debugger import _debug
        return _debug
    raise AttributeError(name)


def _run_task(args):
    """复用 Worker 的版本选择，兼容单文件、注册名与旧命令行参数。"""
    from .local import run_job, JobRegistryError, _run_trial

    target = args.target
    options = any(value is not None for value in (args.record_id, args.cdp, args.shop, args.consumer))
    if target.lower().endswith(".json") or Path(target).is_file():
        # 禁止忽略调用方追加的试跑开关，否则可能意外执行文件中的正式任务。
        if options or args.dry_run or args.payload is not None:
            raise JobFileError("任务文件不能混用额外参数，请在文件中设置提交模式")
        task = load_job_file(target)
        job, payload, packages = task["job"], task["payload"], task["env_packages"]
    else:
        job, packages = target, []
        if args.payload is not None:
            if options or args.dry_run:
                raise JobFileError("--payload 不能与快捷参数混用")
            try:
                payload = json.loads(args.payload)
            except json.JSONDecodeError as exc:
                raise JobFileError("--payload 不是有效的 JSON") from exc
            if not isinstance(payload, dict):
                raise JobFileError("--payload 必须是 JSON 对象")
        else:
            # 快捷入口只处理单条记录，缺少参数时不得启动上架。
            if not args.record_id and not args.dry_run:
                raise JobFileError("请提供任务文件、--payload 或 --record-id，不能仅凭应用名执行")
            payload = {"record_id": args.record_id, "mode": "once",
                       "cdp_url": args.cdp, "shop": args.shop, "consumer": args.consumer,
                       "do_submit": not args.dry_run}
    try:
        result = _run_trial(job, payload) if args.dry_run else run_job(job, payload, packages=packages)
    except JobFileError:
        raise
    except JobRegistryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        # 业务异常可能携带请求参数，终端只报告异常类型。
        print(f"任务执行失败 {type(exc).__name__}，请检查任务日志", file=sys.stderr)
        return 1
    ok = result.get("ok") is True
    print(json.dumps({"ok": ok}))
    return 0 if ok else 2


def _main(argv=None):
    parser = argparse.ArgumentParser(description="本地可信应用包管理")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("install").add_argument("archive", type=Path)
    activate = commands.add_parser("activate")
    activate.add_argument("job")
    activate.add_argument("version")
    commands.add_parser("list").add_argument("--installed", action="store_true", help="仅显示已安装版本")
    run = commands.add_parser("run", help="优先使用已安装版本，开发环境可运行源码")
    run.add_argument("target", help="任务 JSON 文件或任务名")
    for option in ("payload", "record-id", "cdp", "shop", "consumer"):
        run.add_argument("--" + option)
    run.add_argument("--dry-run", action="store_true", help="按平台试跑，天猫会保存仓库草稿")
    raw = list(sys.argv[1:] if argv is None else argv)
    # 旧开发命令按需转发，设备运行和安装时不会导入开发工具。
    if raw and raw[0] in {"debug", "build", "bundle", "export", "sdk"}:
        try:
            from enling_adk.__main__ import _main as develop
        except ModuleNotFoundError as exc:
            if exc.name != "enling_adk":
                raise
            parser.error("当前为执行环境，请在开发工程中使用该命令")
        return develop(raw)
    if len(raw) == 1 and not raw[0].startswith("-") and (raw[0].lower().endswith(".json") or (raw[0] not in commands.choices and Path(raw[0]).is_file())):
        raw.insert(0, "run")
    args = parser.parse_args(raw)
    if args.action == "install":
        _install(args.archive)
    elif args.action == "activate":
        _activate(args.job, args.version)
    elif args.action == "list":
        from taskhub_core.envload import load_envs
        from .local import list_jobs

        load_envs()
        versions = installed_versions()
        # 使用签名安装器核验过的版本，避免已安装的签名应用显示为源码任务。
        from .registry import _plugins
        plugins = _plugins()
        if plugins is not None:
            versions.update(plugins.installed())
        # 保留安装版本映射，多出的源码任务用 JSON null 表示尚未安装。
        print(json.dumps(versions if args.installed else {job: versions.get(job) for job in list_jobs()}))
    else:
        try:
            return _run_task(args)
        except JobFileError as exc:
            parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
