"""恩零插件管理。安装权限属于设备管理员，调度消息只允许选择已安装的应用。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import urlopen
from zipfile import ZipFile
import enling_runtime as runtime

LIMIT = 4 * 1024 * 1024
NAME = r"plugin_[a-z][a-z0-9_]{0,63}"
VERSION = r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}"


def root():
    return Path(os.getenv("ENLING_PLUGIN_HOME") or Path.home() / ".enling/plugins").resolve()


def check(value, pattern):
    # 白名单同时限制路径组成，禁止任务名跳出设备本地插件目录。
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("插件标识或版本无效")
    return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def inspect_package(path, *, building=False):
    if not building:
        runtime.verify(path)
    # 纯 Python 依赖由发布人放入 vendor，不解压任意路径，也不执行安装脚本。
    with ZipFile(path) as z:
        names = set(z.namelist())
        extra = names - {"main.py", "manifest.json"}
        if len(names) != len(z.namelist()) or len(names) > 1024 or any(
            not re.fullmatch(r"vendor/(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+[.]py", n) for n in extra
        ):
            raise ValueError("仅允许 vendor 中的 Python 源文件")
        if not {"main.py", "manifest.json"} <= names or sum(
            f.file_size for f in z.infolist()
        ) > LIMIT:
            raise ValueError("插件文件清单或大小不符合规范")
        for module in extra:
            compile(z.read(module), module, "exec")
        meta = json.loads(z.read("manifest.json"))
        runtime.requirements(meta)
        fields = meta.get("fields", [])
        if not isinstance(fields, list) or len(fields) > 40:
            raise ValueError("表单字段数量无效")
        seen = set()
        for field in fields:
            if not isinstance(field, dict) or field.get("kind") not in ("integers","files","text"):
                raise ValueError("不支持的表单字段")
            key = check(field.get("key"), r"[a-z][a-zA-Z0-9_]{0,63}")
            if key in seen or key in ("constructor","prototype") or not isinstance(field.get("label"), str):
                raise ValueError("表单字段重复或缺少标题")
            seen.add(key)
            if field["kind"] == "files":
                options = field.get("options")
                if not isinstance(options,list) or not options or not all(isinstance(o,str) and o for o in options):
                    raise ValueError("请填写素材类型")

        check(meta["id"], NAME)
        check(meta["version"], VERSION)
        if meta.get("api") != 1 or meta.get("entry") != "main:run":
            raise ValueError("不支持的插件协议")
        compile(z.read("main.py"), "main.py", "exec")
        return meta


def build(folder, out):
    folder, out = Path(folder), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        pack = Path(tmp) / "build.zip"
        with ZipFile(pack, "w") as z:
            for name in ("main.py", "manifest.json"):
                z.write(folder / name, name)
            # 只打包白名单中的解析器和列定义，不复制登录模块、凭据或业务数据库配置。
            repo = Path(__file__).resolve().parent
            if folder.resolve() == repo / "plugins" / "goods_overview":
                z.writestr("vendor/overview/__init__.py", "")
                for module in ("parser.py","goods_overview_columns.py"):
                    z.write(repo / "bianjie" / "collect" / module, "vendor/overview/" + module)
            # 只从仓库内固定目录组合这条工作流，清单不能指定任意文件路径。
            # 两个步骤随包分发，设备仅准备一次 Pillow 环境，回退整包时同步回退组件。
            if folder.resolve() == repo / "plugins" / "tmall_main_review":
                manifest = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
                steps, dependencies = [], []
                for part, alias in (("tmall_image_order", "review_order"), ("tmall_image_check", "review_check")):
                    source = repo / "plugins" / part
                    info = json.loads((source / "manifest.json").read_text(encoding="utf8"))
                    steps.append({"id": info["id"], "version": info["version"]})
                    dependencies.extend(info.get("dependencies", []))
                    z.write(source / "main.py", f"vendor/{alias}.py")
                if manifest.get("steps") != steps or manifest.get("dependencies") != dependencies:
                    raise ValueError("天猫主图预检组件或依赖版本发生变化，请复核工作流清单")
            for module in sorted((folder / "vendor").rglob("*.py")):
                if not module.resolve().is_relative_to(folder.resolve()):
                    raise ValueError("依赖路径不能超出插件目录")
                z.write(module, module.relative_to(folder).as_posix())
        if pack.stat().st_size > LIMIT:
            raise ValueError("安装包超过大小上限")
        meta = inspect_package(pack, building=True)
        dest = out / (meta["id"] + "-" + meta["version"] + ".enplugin")
        with dest.open("xb") as f:
            f.write(pack.read_bytes())
        return dest


def install(source, sha):
    # 摘要必须由管理员通过可信渠道单独获得，禁止从任务参数自动接受下载地址。
    check(sha, "[a-f0-9]{64}")
    if source.startswith("https://"):
        with urlopen(source, timeout=30) as response:
            if urlsplit(response.url).scheme != "https":
                raise ValueError("下载地址必须使用 HTTPS")
            data = response.read(LIMIT + 1)
    else:
        with open(source, "rb") as f:
            data = f.read(LIMIT + 1)
    if len(data) > LIMIT or digest(data) != sha:
        raise ValueError("安装包超限或摘要不符")
    root().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root()) as tmp:
        pack = Path(tmp) / "package"
        pack.write_bytes(data)
        meta = inspect_package(pack)
        directory = root() / meta["id"]
        directory.mkdir(exist_ok=True)
        target = directory / (meta["version"] + ".enplugin")
        # 同版本不可覆盖。硬链接让并发安装只能发布完整文件。
        try:
            os.link(pack, target)
        except FileExistsError:
            if digest(target.read_bytes()) != sha:
                raise ValueError("版本已存在，请提升版本号")
        activate(meta["id"], meta["version"], sha)
        return meta


def activate(name, version, sha=None):
    directory = root() / check(name, NAME)
    pack = directory / (check(version, VERSION) + ".enplugin")
    actual = digest(pack.read_bytes())
    if sha is not None and actual != sha:
        raise ValueError("安装包已改变")
    meta = inspect_package(pack)
    if meta["id"] != name or meta["version"] != version:
        raise ValueError("版本与清单不一致")
    lib = runtime.prepare(pack, meta, actual)
    current = directory / "active.json"
    if current.exists() and current.read_text(encoding="utf8") == json.dumps([version, actual]):
        return
    # 只试加载入口，不调用 run，避免预检导致重复上架、采集或写库。
    with tempfile.TemporaryDirectory() as work:
        subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", RUNNER,
                        str(pack),lib,"check"], cwd=work, check=True, timeout=30,
                       env={k:os.environ[k] for k in ("SYSTEMROOT","TEMP","TMP","LANG") if k in os.environ})
    # 原子切换指针，已启动的任务继续执行原版本。
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        pointer = Path(tmp) / "active"
        pointer.write_text(json.dumps([version, actual]), encoding="utf8")
        pointer.replace(directory / "active.json")


def installed():
    return {p.parent.name: json.loads(p.read_text(encoding="utf8"))[0]
            for p in root().glob("plugin_*/active.json") if re.fullmatch(NAME, p.parent.name)}


# 通过标准输入传参，避免把业务数据写到命令行。插件日志与返回结果分流。
RUNNER = """
import contextlib, json, sys
from types import SimpleNamespace
if sys.argv[2]:
    sys.path.append(sys.argv[2])
sys.path.extend([sys.argv[1], sys.argv[1] + "/vendor"])
with contextlib.redirect_stdout(sys.stderr):
    from main import run
    if sys.argv[3:] == ["check"]:
        if not callable(run):
            raise TypeError("run must be callable")
        sys.exit(0)
    result = run(SimpleNamespace(params=json.load(sys.stdin)))
print(json.dumps(result, allow_nan=False))
"""


def execute(name, payload):
    directory = root() / check(name, NAME)
    version, sha = json.loads((directory / "active.json").read_text(encoding="utf8"))
    payload = dict(payload)
    if payload.pop("_plugin_version", version) != version:
        raise ValueError("任务要求的插件版本与当前设备不符")
    pack = directory / (check(version, VERSION) + ".enplugin")
    if digest(pack.read_bytes()) != sha:
        raise ValueError("运行包完整性校验失败")
    meta = inspect_package(pack)
    lib = runtime.prepare(pack, meta, sha)
    # -I -S 禁止加载用户路径及系统第三方包。只继承必要系统变量，不转交调度服务密钥。
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP", "LANG") if k in os.environ}
    if name == "plugin_goods_overview" and os.getenv("ENLING_REPORT_ROOT"):
        env["ENLING_REPORT_ROOT"] = str(Path(os.environ["ENLING_REPORT_ROOT"]).resolve())
    # 只有两条图片校验入口需要素材根目录，工作流内部仍由原检查器限制相对路径。
    if name in {"plugin_tmall_image_check", "plugin_tmall_main_review"} and os.getenv("ENLING_MEDIA_ROOT"):
        env["ENLING_MEDIA_ROOT"] = str(Path(os.environ["ENLING_MEDIA_ROOT"]).resolve())
    with tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-X", "utf8", "-c", RUNNER, str(pack), lib],
            cwd=cwd, env=env, input=json.dumps(payload), encoding="utf8",
            stdout=subprocess.PIPE, timeout=300, check=True,
        )
    result = json.loads(proc.stdout)
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise ValueError("插件必须返回包含布尔值 ok 的对象")
    return result


def catalog(folder):
    """只从发布目录生成静态页面，不暴露项目源码、配置或企业业务数据。"""
    from html import escape
    folder = Path(folder)
    rows = []
    for path in sorted(folder.glob("*.enplugin")):
        meta = inspect_package(path)
        expected = meta["id"] + "-" + meta["version"] + ".enplugin"
        if path.name != expected:
            raise ValueError("发布包文件名与清单不一致")
        title = escape(str(meta.get("name", meta["id"])))
        rows.append(f'<article><a download href="{expected}">下载安装包 ↓</a>'
                    f'<h2>{title}</h2>{meta["id"]} · v{meta["version"]}'
                    f'<p>SHA-256</p><code>{digest(path.read_bytes())}</code></article>')
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>恩零 · 应用下载中心</title>
<style>body{background:#f3f6fc;color:#142342;font:16px/1.7 system-ui;max-width:900px;margin:8vh auto;padding:0 5%}
article{background:white;padding:28px;margin:20px 0;border:1px solid #dce6f7;border-radius:16px}
a{float:right;color:#245bec;text-decoration:none}h2{margin:0}code{overflow-wrap:anywhere}
b{color:#245bec}p{margin-bottom:4px;color:#52627b}</style>
<b>恩零 N⁰</b><h1>应用下载中心</h1><p>安装前，请向管理员核对安装包摘要。业务数据在执行设备上处理。</p>"""
    (folder / "index.html").write_text(page + "".join(rows) + "</html>", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action, fields in {"sign": ["path", "private", "out"], "catalog": ["folder"], "build": ["folder", "out"], "install": ["source", "sha"],
                           "activate": ["name", "version"], "list": [], "run": ["name", "payload"]}.items():
        cmd = commands.add_parser(action)
        for field in fields:
            cmd.add_argument(field)
    args = parser.parse_args()
    if args.action == "sign":
        path = runtime.sign(args.path, args.private, args.out)
        print(path, digest(path.read_bytes()))
    elif args.action == "catalog":
        catalog(args.folder)
    elif args.action == "build":
        path = build(args.folder, args.out)
        print(path, digest(path.read_bytes()))
    elif args.action == "install":
        print(install(args.source, args.sha))
    elif args.action == "activate":
        activate(args.name, args.version)
    elif args.action == "list":
        print(installed())
    else:
        from apps.registry import run_job
        check(args.name, NAME)
        print(run_job(args.name, json.loads(args.payload)))


if __name__ == "__main__":
    main()
