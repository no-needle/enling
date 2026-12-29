"""从实际 Worker 构建包检查应用边界，并生成可比对的依赖清单。

执行 python -m scripts.audit_app_dependencies 检查，显式加 --write 才更新文档。
解析语法树不会执行应用，因而也不会连接网关、加载账号或触发商品提交。
"""

import argparse  # 区分只读检查与更新文件，方便本地和持续集成使用。
import ast  # 遍历模块和函数内部的静态导入，包含延迟加载的路径。
import json  # 读取应用和套件版本。
from pathlib import Path  # 从当前脚本定位仓库，避免依赖运行目录。
from tempfile import TemporaryDirectory  # 重新构建到临时目录，避免误读过期的 dist。
from zipfile import ZipFile  # 查看实际归档成员，不解压也不运行应用脚本。

from enling_adk.builder import _build
from enling_adk.validator import _PUBLIC_SDK
from enling_adk.wheel import _resolve
from taskhub_contracts.forms import _validate_forms
from taskhub_contracts.collection_jobs import COLLECTION_JOBS, PLAN_JOBS
from taskhub_contracts.publishing import PRODUCT_NODES, PUBLISH_FLOWS, REVIEW_FLOWS

_ROOT = Path(__file__).resolve().parents[1]
_REPORT = _ROOT / "applications" / "DEPENDENCIES.md"
from enling_adk.validator import _check_entry, _check, _imports, _check_direction, _FORBIDDEN, _INTERNAL, _PLATFORMS


def _check_sdks():
    """分别检查每个 wheel 的传递依赖，避免完整应用中的其他 SDK 掩盖漏项。"""
    lock = {"taskhub-" + p.parent.name: json.loads(p.read_text("utf8"))["version"] for p in (_ROOT / "sdks").glob("*/sdk.json")}
    packages = _resolve(lock)
    for name, (spec, _) in packages.items():
        closure = _resolve({name: spec["version"]}, complete=False)
        # 领域包可以调用平台，反方向即使没有 import 也不应通过发行依赖带入业务代码。
        owners = {key.partition("/")[0] for key in spec["files"]}
        if owners & _PLATFORMS and ("domains" in owners or any(
                key.startswith("domains/") for _, files in closure.values()
                for key in files)):
            raise ValueError(f"{name} 平台 SDK 不应携带领域模块")
        modules = {path[:-3].replace("/", ".").removesuffix(".__init__")
                   for _, files in closure.values() for path in files if path.endswith(".py")}
        for path, file in packages[name][1].items():
            if path.partition("/")[0] in _FORBIDDEN | {"applications"}:
                raise ValueError(f"{name} 不能提供业务应用或调度服务 {path}")
            if not path.endswith(".py"):
                continue
            for line, module in _imports(path, file.read_bytes()):
                _check_direction(path, line, module)
                if module.partition(".")[0] in _INTERNAL and module not in modules and not any(
                        item.startswith(module + ".") for item in modules):
                    raise ValueError(f"{name} 的 {path}:{line} 缺少 SDK 依赖 {module}")
    return set(packages)


def _check_hosts():
    """审计实际运行的宿主，防止绕过 SDK 直接加载业务或硬编码插件。"""
    forbidden = {"apps", "applications", "domains", "platforms", "plugins",
                 "pdd", "tmall", "doudian", "kwaixiaodian", "bianjie"}
    signed = {file.parent: data["app_id"] for file in (_ROOT / "applications").glob("*/app.json")
              if (data := json.loads(file.read_text("utf8"))).get("delivery") == "signed"}
    ids = set(signed.values())
    sources = [_ROOT / name for name in ("scripts/build_lite.py", "scripts/build_server.py",
                                         "scripts/build_worker.py", "scripts/lite_executor.py")]
    for folder in ("scheduler", "taskhub_server", "sdks/runtime/src", "sdks/contracts/src",
                   "sdks/job-names/src", "sdks/signed/src", "sdks/devtools/src", *signed):
        sources.extend((_ROOT / folder).rglob("*.py"))
    for module in _PUBLIC_SDK:
        sources.extend((_ROOT / "sdks" / module[8:] / "src" / module).glob("*.py"))
    for path in sources:
        # 签名插件由独立进程加载，不能从开发仓库借用宿主、共享业务或其他插件。
        plugin = any(parent in signed for parent in path.parents)
        blocked = forbidden | _PUBLIC_SDK | {"common", "scheduler", "taskhub_sdk", "taskhub_server",
                               "taskhub_contracts", "enling_plugins", "enling_runtime"} if plugin else forbidden
        for node in ast.walk(ast.parse(path.read_text("utf-8-sig"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module]
            elif (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
                  and isinstance(node.args[0].value, str)
                  and (getattr(node.func, "id", "") in {"__import__", "import_module"}
                       or getattr(node.func, "attr", "") == "import_module")):
                names = [node.args[0].value]
            elif not plugin and isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in ids:
                raise ValueError(f"{path}:{node.lineno} 宿主硬编码插件标识")
            else:
                continue
            for name in names:
                if name.split(".")[0] in blocked:
                    raise ValueError(f"{path}:{node.lineno} 禁止跨层引用 {name}")


def _report(*, sync_all=False, candidate=None, changes=None):
    _check_hosts()
    rows = ["# 应用依赖清单", "",
            "按每个应用实际构建出的 Worker 包统计，表中列出随包交付的模块，运行时按需加载。",
            "每个包都包含 taskhub_sdk、taskhub_gateway、taskhub_core.defaults、taskhub_core.envload 和 taskhub_core.runlog。",
            "开发时安装各自锁定的本地 SDK wheel，Worker 使用安装包中的同版源码。第三方包精确版本见各工程 requirements.lock。", "",
            "| 应用 | 版本 | 开发运行库 wheel | 平台及共享库 | 额外公共 SDK | 应用配置模板 |",
            "| --- | --- | --- | --- | --- | --- |"]
    unused = _check_sdks()
    versions = {}
    forms = {}
    with TemporaryDirectory() as tmp:
        # 旧应用也走统一构建命令。这里只校验离线包，设备仍须独立验签和授权。
        signed = []
        for path in sorted((_ROOT / "applications").glob("*/app.json")):
            meta = json.loads(path.read_text("utf8"))
            if meta.get("delivery") == "signed":
                package = _build(path, Path(tmp))
                signed.append((meta["app_id"], meta["version"], package.name))
        # 创建时直接校验临时工程。正式目录最后才可见，失败时无需删除业务目录。
        projects = list((_ROOT / "applications").glob("*/app.json"))
        if candidate is not None:
            projects.append(candidate / "app.json")
        for path in sorted(projects, key=lambda item: item.parent.name):
            config = json.loads(path.read_text("utf8"))
            if config.get("delivery") == "signed":
                continue
            job = config["app_id"]
            if "form.json" in config["development_files"]:
                forms[job] = json.loads(path.with_name("form.json").read_text("utf8"))
            versions[job] = config["version"]
            unused.difference_update(config["sdk_lock"])
            with ZipFile(_build(path, Path(tmp))) as archive:
                libs, common = _check(archive, job)
            wheel = "、".join(f"[{k}=={v}](../sdks/{k[8:]}/sdk.json)" for k, v in config["sdk_lock"].items())
            columns = [f"[{job}]({job}/app.json)", config["version"], wheel,
                       "、".join(libs) or "无", "、".join(common) or "无", f"[.env.example]({job}/.env.example)"]
            rows.append("| " + " | ".join(columns) + " |")
    # 云码保留为可选开发包，当前应用在验证时暂停，不能为通过审计强制引入。
    unused.difference_update({"taskhub-jfbym", "taskhub-devtools", "taskhub-signed"})
    if unused:
        raise ValueError(f"存在未被应用使用的 SDK {sorted(unused)}")
    jobs = [*PRODUCT_NODES, *PUBLISH_FLOWS, *REVIEW_FLOWS, *COLLECTION_JOBS, *PLAN_JOBS]
    if len(jobs) != len(set(jobs)) or set(jobs) - versions.keys():
        raise ValueError("工作流之间有重复的任务名或缺少对应应用")
    # 完整套件由全部通过检查的工程生成。生产套件仍需显式选择成员并锁定版本。
    pending = None
    # 路径变更或清单遗失时必须报错，避免空目录导致版本检查全部跳过。
    folder = _ROOT / "deploy" / "bundles"
    if not (folder / "all_applications.json").is_file():
        raise ValueError("缺少完整应用套件清单")
    for path in sorted(folder.glob("*.json")):
        manifest = json.loads(path.read_text("utf8"))
        members = manifest["apps"]
        if path.stem == "all_applications" and sync_all and members != versions:
            major, minor, patch = manifest["version"].split(".")
            manifest.update(apps=versions, version=f"{major}.{minor}.{int(patch)+1}")
            pending = path, manifest
            continue
        if any(versions.get(job) != version for job, version in members.items()):
            raise ValueError(f"套件引用缺失或版本过期 {path.name}")
        if path.stem == "all_applications" and versions != members:
            raise ValueError("完整套件与独立应用目录不一致")
    _validate_forms(forms)
    catalog = _ROOT / "sdks/contracts/src/taskhub_contracts/workflows/forms.json"
    if not catalog.exists() or json.loads(catalog.read_text("utf8")) != forms:
        if not sync_all:
            raise ValueError("表单目录与应用不一致，请执行 python -m scripts.audit_app_dependencies --write")
        updates = {catalog: forms}
    else:
        updates = {}
    if pending:
        path, manifest = pending
        updates[path] = manifest
    for path, data in updates.items():
        content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        if changes is not None:
            changes[path] = content
        else:
            draft = path.with_suffix(".json.tmp")
            draft.write_text(content, encoding="utf8")
            draft.replace(path)
    if signed:
        rows.extend(["", "## 兼容签名应用", "", "以下应用独立验签和安装，不随普通套件分发。", "",
                     "| 应用 | 版本 | 构建文件 |", "| --- | --- | --- |"])
        rows.extend("| " + " | ".join(row) + " |" for row in signed)
    rows.extend(["", "运行 `python -m scripts.audit_app_dependencies --write` 更新本文件。"
                 "检查覆盖实际打包文件、普通导入、相对导入、入口、自检模块和套件版本，不执行动态导入或线上业务。",
                 "架构边界和运行条件见[解耦说明](README.md#解耦边界)。", ""])
    return "\n".join(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="检查独立应用的依赖与套件版本")
    parser.add_argument("--write", action="store_true", help="更新应用依赖清单、管理端表单目录与完整套件")
    args = parser.parse_args()
    report = _report(sync_all=args.write)
    if args.write:
        _REPORT.write_text(report, encoding="utf8")
    elif not _REPORT.exists() or _REPORT.read_text("utf8") != report:
        parser.error("清单与构建结果不符，请加 --write 更新")
    print("应用依赖边界与套件检查通过")
