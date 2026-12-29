"""构建、导出与全仓审计共用同一套离线规则，不导入客户代码。"""

import json  # 读取应用清单和本地任务文件。
from pathlib import Path  # 约束源文件和目标目录。
import tomllib  # 检查独立工程元数据和运行库版本约束。
import ast  # 解析入口和静态引用，避免检查时触发真实业务操作。
from importlib.util import resolve_name  # 根据调用模块位置还原相对导入。

from taskhub_contracts.form_schema import _validate_forms
from taskhub_sdk.manifest import _identity, _resource_names
from .wheel import _resolve

_FORBIDDEN = {"apps", "scheduler", "taskhub_server", "platforms"}
_PUBLIC_SDK = {'taskhub_feishu', 'taskhub_db', 'taskhub_gateway', 'taskhub_phone', 'taskhub_browser', 'taskhub_collection', 'taskhub_core', 'taskhub_sms', 'taskhub_jfbym'}
_INTERNAL = _PUBLIC_SDK | {"taskhub_runtime", "common", "taskhub_sdk", "domains", "taskhub_contracts",
             "applications", "bianjie", "doudian", "pdd", "tmall", "kwaixiaodian"}


def _imports(path, data):
    # 包内相对导入在 __init__.py 和普通模块中均以所在目录为起点。
    package = path.rpartition("/")[0].replace("/", ".")
    for node in ast.walk(ast.parse(data, filename=path)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            if base in {"applications", "apps"}:
                for alias in node.names:
                    yield node.lineno, base + "." + alias.name
            else:
                yield node.lineno, base


_PLATFORMS = {"bianjie", "doudian", "pdd", "tmall", "kwaixiaodian"}


def _check_direction(path, line, module):
    """只判断实际导入方向，平台实现不可依赖应用，也不能借同包分发引用其他平台。"""
    owner = path.partition("/")[0]
    target = module.partition(".")[0]
    # 只有历史命令入口可转发开发操作，运行库和业务代码都不能依赖构建器。
    if (target == "enling_adk" and owner != "enling_adk"
            and path not in {"enling_plugins.py", "taskhub_sdk/__main__.py", "taskhub_sdk/sdks.py"}):
        raise ValueError(f"{path}:{line} 运行代码不能依赖开发工具 {module}")
    if owner == "applications" and target == "taskhub_runtime":
        raise ValueError(f"{path}:{line} 应用不能直接操作设备运行层 {module}")
    if (target in _FORBIDDEN
            or (target == "applications" and owner != "applications")
            or (owner in _PLATFORMS and target in (_PLATFORMS - {owner}) | {"domains"})
            or (owner in _PUBLIC_SDK | {"common"} and target in _PLATFORMS | {"domains"})):
        raise ValueError(f"{path}:{line} 禁止跨层引用 {module}")


def _check(archive, job):
    # 执行包只含运行依赖，避免将构建器一同分发到设备。
    if any(p.startswith("enling_adk/") or p == "taskhub_sdk/sdks.py" for p in archive.namelist()):
        raise ValueError(f"{job} 执行包包含开发工具")
    paths = [p for p in archive.namelist() if p.endswith(".py")]
    modules = {path[:-3].replace("/", ".").removesuffix(".__init__") for path in paths}
    # 命名空间包可以没有 __init__.py，仍能导入声明的子模块。
    available = set(modules)
    for module in modules:
        parts = module.split(".")
        available.update(".".join(parts[:i]) for i in range(1, len(parts)))
    # Worker 通过 import_module 加载清单中的自检模块。静态导入即使全对，
    # 旧路径残留在 checks 里仍会导致独立安装失败，因此要核对实际归档。
    config = json.loads(archive.read("app.json"))
    entry = config["entrypoint"].partition(":")[0]
    if config["entrypoint"] != f"applications.{job}.main:run" or entry not in modules:
        raise ValueError(f"{job} 入口与归档不符 {entry}")
    for module in config.get("checks", []):
        root = module.partition(".")[0]
        if root in _FORBIDDEN or (root in _INTERNAL and module not in available):
            raise ValueError(f"{job} 自检模块不在本应用内 {module}")
    for path in paths:
        for line, name in [(0, path[:-3].replace("/", ".")), *_imports(path, archive.read(path))]:
            if line:
                _check_direction(path, line, name)
            root = name.partition(".")[0]
            if root in _FORBIDDEN or (root == "applications" and name.split(".")[1:2] != [job]):
                raise ValueError(f"{job} 的 {path}:{line} 越界引用 {name}")
            if line and root in _INTERNAL and name not in available:
                raise ValueError(f"{job} 的 {path}:{line} 缺少内部依赖 {name}")
    # 按实际安装路径区分平台和公共 SDK，避免把系统包误报为平台。
    shared = {p.partition("/")[0] for p in paths} & _PUBLIC_SDK
    business = {".".join(p.split("/")[:2]) if p.startswith("domains/") else p.partition("/")[0] for p in paths}
    return sorted(business - shared - {"applications", "taskhub_sdk", "taskhub_runtime", "taskhub_contracts"}), sorted(
        shared - {"taskhub_core", "taskhub_gateway"}
    )


def _check_entry(path, config):
    """应用只暴露回调。允许旧模块直接报错，引导使用者回到 SDK 的版本与日志管理。"""
    if config["entrypoint"] != f"applications.{config['app_id']}.main:run":
        raise ValueError(f"{path} 入口必须指向本应用的 main:run")
    for name in config["project_sources"]:
        file = path.parent / name
        tree = ast.parse(file.read_bytes(), filename=str(file))
        for node in tree.body:
            if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
                continue
            if not any(isinstance(item, ast.Constant) and item.value == "__main__"
                       for item in ast.walk(node.test)):
                continue
            # 只允许一条显式退出语句，防止再次添加本地参数解析或直接调用发布逻辑。
            if not (len(node.body) == 1 and isinstance(node.body[0], ast.Raise)
                    and isinstance(node.body[0].exc, ast.Call)
                    and getattr(node.body[0].exc.func, "id", None) == "SystemExit"
                    and len(node.body[0].exc.args) == 1
                    and isinstance(node.body[0].exc.args[0], ast.Constant)
                    and not node.body[0].exc.keywords):
                raise ValueError(f"{file}:{node.lineno} 应用不应另设执行入口")


def _runtime_sources(config):
    """从当前开发环境的公共库取源码，独立工程中这些模块由本地 wheel 安装。"""
    from .dependencies import _locks
    # 避免新工程继续声明运行时已不读取的第二份配置。
    if config.get("env_packages") or any(name.endswith("/.env.example") for name in config.get("development_files", [])):
        raise ValueError("每个应用只允许在工程根目录维护一份 .env.example")
    expected, pins = _locks(config["sdk"])
    if "taskhub-devtools" in expected:
        raise ValueError("执行包不允许包含开发工具")
    if config.get("environment_scope") != "application" or expected != config["sdk_lock"] or pins != config["dependencies"]:
        raise ValueError("应用环境声明或全部 SDK 锁不匹配，请执行 python -m enling_adk lock")
    packages = _resolve(config["sdk_lock"])
    sources = {key: path for _, files in packages.values() for key, path in files.items()}
    # 建表脚本随开发 wheel 交付给部署人员，设备执行应用不需要数据库建表权限。
    sources = {key: path for key, path in sources.items() if not key.startswith("taskhub_collection/sql/")}
    if {key for key in sources if not key.endswith(".py")} != _resource_names(config):
        raise ValueError("SDK 静态资源与应用声明不符")
    if {pin for spec, _ in packages.values() for pin in spec["dependencies"]} != set(config["dependencies"]):
        raise ValueError("应用第三方依赖与 SDK 声明不符")
    # 开发 wheel 包含构建工具供独立工程使用，设备不负责构建或导出。
    return {k: v for k, v in sources.items() if not k.startswith("enling_adk/") and k not in {"taskhub_sdk/sdks.py", "taskhub_contracts/form_schema.py"}}


def _project_metadata(base, config):
    """同时校验开发版和部署版，避免改动版本后把旧依赖作为新包发布。"""
    job, version = _identity(config)
    project = tomllib.loads((base / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    if project["version"] != version or job != base.name:
        raise ValueError("工程目录、项目版本与应用清单不匹配")
    if project["dependencies"] != [f"{k}=={v}" for k, v in config["sdk_lock"].items()]:
        raise ValueError("工程与应用清单的 SDK 版本不一致")



    path = base / "app.json"
    caps = config.get("capabilities", {})
    if not isinstance(caps, dict) or not isinstance(caps.get("browser"), bool):
        raise ValueError(f"{job} 的 capabilities.browser 必须是布尔值")
    # 打包遗漏新增模块会让仓库测试通过而独立工程失败，直接比较实际源码集合。
    sources = {f.relative_to(path.parent).as_posix() for f in (path.parent / "src").rglob("*.py")} | {"main.py", "__init__.py"}
    if sources != set(config["project_sources"]):
        raise ValueError(f"{job} 清单与源码不符 {sources ^ set(config['project_sources'])}")
    _check_entry(path, config)
    # 复用实际运行时解析器，避免随工程交付的任务误启动另一个应用。
    from taskhub_sdk.jobfile import load_job_file
    for sample in (path.parent / "jobs").rglob("*.json"):
        relative = sample.relative_to(path.parent).as_posix()
        if (sample.is_symlink() or relative not in config["development_files"]
                or load_job_file(sample)["job"] != job):
            raise ValueError(f"{job} 任务样例未声明或应用标识不一致 {relative}")
    tests = {f.relative_to(path.parent).as_posix() for f in (path.parent / "tests").rglob("test_*.py")}
    if not tests or not tests.issubset(config["development_files"]):
        raise ValueError(f"{job} 独立开发包缺少业务测试")
    # 仅合并显式交付的字段描述。业务代码、凭据和环境模板不进入网关。
    form = path.with_name("form.json")
    if form.exists() or "form.json" in config["development_files"]:
        if "form.json" not in config["development_files"] or form.is_symlink():
            raise ValueError(f"{job} 的 form.json 必须是开发包内的普通文件")
        _validate_forms({job: json.loads(form.read_text("utf8"))})

    # 导出时同样验证依赖锁与源码入口，防止交付后才发现无法构建。
    for rel in config["development_files"]:
        file = base / rel
        if not file.resolve().is_relative_to(base) or not file.is_file() or file.is_symlink():
            raise ValueError(f"开发文件无效 {rel}")
    pins = (base / "requirements.lock").read_text("utf8").splitlines()
    if [line.strip() for line in pins if line.strip() and not line.lstrip().startswith("#")] != config["dependencies"]:
        raise ValueError("开发依赖锁与 Worker 清单不一致")
    _entry_function(base, config, "main", "run", set())


def _entry_function(base, config, module, symbol, seen):
    """沿本工程的显式再导出查到同步函数。只接受可传入一个位置参数的入口。"""
    name = module.replace(".", "/") + ".py"
    if name not in config["project_sources"] or (module, symbol) in seen:
        raise ValueError(f"找不到应用入口 {module}.{symbol}")
    seen.add((module, symbol))
    tree = ast.parse((base / name).read_bytes())
    for node in reversed(tree.body):
        if isinstance(node, ast.FunctionDef) and node.name == symbol:
            args = node.args
            count = len(args.posonlyargs) + len(args.args)
            if (count or args.vararg) and count - len(args.defaults) <= 1 and None not in args.kw_defaults:
                return
            break
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
            for alias in node.names:
                if (alias.asname or alias.name) == symbol:
                    target = ".".join([*module.split(".")[:-1], node.module])
                    return _entry_function(base, config, target, alias.name, seen)
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and any(
                isinstance(x, ast.Name) and x.id == symbol and isinstance(x.ctx, ast.Store)
                for x in ast.walk(node)):
            break
    raise ValueError(f"应用缺少单参数同步入口 {module}.{symbol}")
