"""开发工具入口。创建、调试和发布均可在独立工程进行，全库审计在主仓库执行。"""

import argparse  # 按子命令验证参数，避免调试参数混入构建命令。
import json  # 读取待构建的 SDK 发行清单。
from pathlib import Path  # 相对路径由当前开发工程确定。

from taskhub_sdk.jobfile import JobFileError
from .builder import _build
from .bundle import _bundle
from .exporter import _export
from .debugger import _debug
from .scaffold import _create, _ROOT, _publish_project
from .wheel import _resolve, _wheel


def _main(argv=None):
    parser = argparse.ArgumentParser(description="恩零应用开发工具")
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("create", help="创建独立应用并更新完整套件")
    create.add_argument("job")
    create.add_argument("--standalone", action="store_true", help="在当前目录新建独立工程")
    commands.add_parser("add", help="添加当前环境中的 SDK 并生成锁文件").add_argument("packages", nargs="+")
    commands.add_parser("lock", help="同步当前工程的依赖与版本")
    create.add_argument("--browser", action="store_true", help="声明设备浏览器互斥")
    commands.add_parser("check", help="审计主仓库应用与套件")
    commands.add_parser("debug", help="调试当前可编辑工程").add_argument("file", type=Path)
    for command in ("build", "bundle", "export", "sdk"):
        build = commands.add_parser(command)
        if command == "bundle":
            build.add_argument("--compact", action="store_true")
        build.add_argument("manifest", type=Path)
        build.add_argument("--output", type=Path, default=Path("dist"))
    sign = commands.add_parser("sign", help="使用发布机私钥签名应用或 SDK")
    sign.add_argument("file", type=Path)
    sign.add_argument("--private", type=Path, required=True)
    sign.add_argument("--output", type=Path, default=Path("dist/signed"))
    for action in ("publish", "history"):
        cmd = commands.add_parser(action, help="发布到企业目录或核验版本历史")
        if action == "publish":
            cmd.add_argument("manifest", type=Path, nargs="?", default=Path("app.json"))
        cmd.add_argument("--repository", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "sign":
        import enling_runtime  # 与 Server 和设备共用现有签名格式，私钥只在本地读取。
        print(enling_runtime.sign(args.file, args.private, args.output))
        return 0
    if args.action in {"publish", "history"}:
        from .repository import _publish, _history
        if args.action == "publish":
            print(_publish(args.manifest, args.repository))
        else:
            print(json.dumps(list(_history(args.repository)), indent=2))
        return 0
    if args.action in {"add", "lock"}:
        from .dependencies import _sync
        _sync(Path("app.json"), getattr(args, "packages", ()))
    elif args.action == "create" and (args.standalone or not (_ROOT / "scripts/audit_app_dependencies.py").is_file()):
        print(_create(Path.cwd(), args.job, browser=args.browser, standalone=True))
    elif args.action in {"create", "check"}:
        if not (_ROOT / "scripts/audit_app_dependencies.py").is_file():
            parser.error("创建和全库检查请在恩零主仓库执行")
        from scripts.audit_app_dependencies import _REPORT, _report
        if args.action == "create":
            try:
                project = _create(_ROOT, args.job, browser=args.browser, publish=_publish_project)
            except (OSError, ValueError) as exc:
                parser.error(str(exc))
            print(f"已创建 {project}")
        elif _report() != _REPORT.read_text("utf8"):
            parser.error("应用依赖清单需要更新")
        else:
            print("应用与套件检查通过")
    elif args.action == "debug":
        try:
            return _debug(args.file)
        except JobFileError as exc:
            parser.error(str(exc))
    elif args.action == "sdk":
        spec = json.loads(args.manifest.read_text("utf8"))
        packages = _resolve({spec["name"]: spec["version"]}, complete=False)
        if packages[spec["name"]][0] != spec:
            raise ValueError("指定清单与 SDK 定义不一致")
        for item, files in packages.values():
            print(_wheel(item, files, args.output / "sdks"))
    elif args.action == "build":
        print(_build(args.manifest, args.output))
    elif args.action == "export":
        _export(args.manifest, args.output)
    elif args.action == "bundle":
        _bundle(args.manifest, args.output / "compact" if args.compact else args.output, compact=args.compact)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
