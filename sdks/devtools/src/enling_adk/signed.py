"""签名应用的源码打包适配器。旧设备继续接收 manifest.json 格式的协议。"""
import json  # 从应用声明生成设备协议。
from pathlib import Path  # 校验每个组件位于允许的工程目录。
import tempfile  # 先完成归档检查，再提交正式制品。
from zipfile import ZipFile, ZipInfo  # 固定入口时间戳以支持幂等构建。
from enling_plugins import check, _names, _resources, _MODULE, NAME, VERSION, LIMIT, runtime, inspect_package
from .wheel import _commit_artifact


def _metadata(folder, root):
    file = folder / "app.json"
    if not file.exists():
        return json.loads(_source(root, folder / "manifest.json").read_text("utf8"))
    data = json.loads(_source(root, file).read_text("utf8"))
    if data.pop("delivery", None) != "signed":
        raise ValueError("签名应用交付类型不正确")
    return dict(id=data.pop("app_id"), api=data.pop("protocol_version"), entry=data.pop("entrypoint"), **data)


def _source(base, path):
    # 不允许越过源目录读取其他项目或宿主机文件，包含经符号链接和 Windows 联接点跳转。
    resolved = path.resolve()
    if not resolved.is_relative_to(base.resolve()) or not resolved.is_file():
        raise ValueError("插件源码路径无效或越界")
    return resolved


def _vendor(archive, folder, meta):
    # 业务库映射只来自仓库维护的发布清单。插件只能引用名称，不接受任意路径或构建命令。
    repo = folder.parent.parent
    libraries = _names(meta.get("libraries", []))
    if libraries:
        registry_file = repo / "applications/libraries.json"
        if not registry_file.is_file():
            raise ValueError("缺少共享模块登记表")
        registry = json.loads(registry_file.read_text("utf8"))
        for alias in libraries:
            if alias not in registry:
                raise ValueError("未知的共享模块")
            entry = registry[alias]
            owner = check(entry["application"], _MODULE)
            source = repo / "applications" / owner / "src"
            archive.writestr(ZipInfo(f"vendor/{alias}/__init__.py"), "")
            for module in _names(entry["modules"]):
                file = _source(repo / "applications", source / (module + ".py"))
                archive.writestr(ZipInfo(f"vendor/{alias}/{module}.py"), file.read_bytes())

    # 每个组件固定一个入口和版本。组件代码连同主包一起签名，不依赖设备当前激活的其他插件。
    aliases = _names(meta.get("component_modules", []))
    steps = meta.get("steps", [])
    if not isinstance(steps, list) or len(steps) != len(aliases):
        raise ValueError("组件与模块清单不一致")
    deps = []
    for step, alias in zip(steps, aliases):
        name = check(step["id"], NAME)
        source = folder.parent / name.removeprefix("plugin_")
        info = _metadata(source, folder.parent)
        if (name == meta["id"] or name != info["id"] or check(step["version"], VERSION) != info["version"]
                or info.get("api") != 1 or info.get("entry") != "main:run"):
            raise ValueError("组件标识、版本或协议不一致")
        if info.get("steps") or info.get("libraries") or (source / "vendor").exists():
            raise ValueError("仅支持独立单文件组件")
        if not set(_resources(info)) <= set(_resources(meta)):
            raise ValueError("组件所需目录未在主包中声明")
        deps.extend(runtime.requirements(info))
        archive.writestr(ZipInfo(f"vendor/{alias}.py"), _source(folder.parent, source / "main.py").read_bytes())
    if steps and list(dict.fromkeys(deps)) != runtime.requirements(meta):
        raise ValueError("组件依赖版本与主包声明不一致")
    for module in sorted((folder / "vendor").rglob("*.py")):
        archive.writestr(ZipInfo(module.relative_to(folder).as_posix()), _source(folder, module).read_bytes())



def _build_signed(folder, out):
    folder, out = Path(folder), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        pack = Path(tmp) / "build.zip"
        with ZipFile(pack, "w") as z:
            folder = folder.resolve()
            meta = _metadata(folder, folder)
            z.writestr(ZipInfo("manifest.json"), json.dumps(meta, ensure_ascii=False).encode())
            z.writestr(ZipInfo("main.py"), _source(folder, folder / "main.py").read_bytes())
            _vendor(z, folder, meta)
        if pack.stat().st_size > LIMIT:
            raise ValueError("安装包超过大小上限")
        meta = inspect_package(pack, building=True)
        dest = out / (meta["id"] + "-" + meta["version"] + ".enplugin")
        _commit_artifact(pack, dest)
        return dest


