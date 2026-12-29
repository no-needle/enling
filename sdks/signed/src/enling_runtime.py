"""插件发布签名和设备侧离线依赖。私钥只用于发布机，设备不接受任务传入的公钥。"""
import base64
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


# 源码位置与设备平铺包不同，设备授权始终从宿主的 deploy 读取。
_BASE = Path(__file__).resolve().parent
if _BASE.parts[-3:] == ("sdks", "signed", "src"):
    _BASE = _BASE.parents[2]


def sign(path, private_path, output):
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = load_pem_private_key(Path(private_path).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("需要 Ed25519 发布私钥")
    data = Path(path).read_bytes()
    # 标准构建包以无注释的 ZIP 目录结束记录收尾。签名仅附加在注释区。
    if data[-22:-18] != b"PK\x05\x06" or data[-2:] != b"\0\0":
        raise ValueError("请使用未签名的原始构建包")
    comment = b"ENLING1:" + base64.b64encode(key.sign(data))
    dest = Path(output) / Path(path).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as stream:
        stream.write(data[:-2] + len(comment).to_bytes(2, "little") + comment)
    return dest


def verify(path):
    # 兼容未启用信任策略的旧部署。配置公钥后缺签、错误签名及错误密钥均阻止执行。
    public = os.environ.get("ENLING_PLUGIN_PUBLIC_KEY")
    # 同步设备和完整发行包默认使用随包公钥。公钥缺失时停止安装与运行。
    deploy = _BASE / "deploy"
    if not public and (os.getenv("ENLING_PLUGIN_SYNC") == "1" or (deploy / "worker.release").exists()):
        public = deploy / "publisher.pem"
        if not public.is_file():
            raise ValueError("设备缺少插件发布公钥")
    if not public:
        return
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    key = load_pem_public_key(Path(public).read_bytes())
    data = Path(path).read_bytes()
    size = 8 + 88
    prefix, comment = data[:-size], data[-size:]
    if (not isinstance(key, Ed25519PublicKey) or not comment.startswith(b"ENLING1:")
            or prefix[-22:-18] != b"PK\x05\x06" or int.from_bytes(prefix[-2:], "little") != size):
        raise ValueError("需要有效的恩零插件签名")
    try:
        key.verify(base64.b64decode(comment[8:], validate=True), prefix[:-2] + b"\0\0")
    except InvalidSignature as exc:
        raise ValueError("插件签名验证失败") from exc


def requirements(meta):
    # 仅支持明确版本的包名，不接受安装参数、网络地址或源代码构建。
    deps = meta.get("dependencies", [])
    if not isinstance(deps, list) or len(deps) > 32 or any(
        not isinstance(d, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*==[0-9]+(?:\.[0-9]+){1,3}", d)
        for d in deps
    ):
        raise ValueError("依赖必须使用 包名==版本 格式")
    return deps


def prepare(pack, meta, sha):
    deps = requirements(meta)
    if not deps:
        return ""
    # 每个安装包与解释器平台独占依赖目录，避免更新影响旧版本回滚。
    target = pack.parent / ("lib-" + sha + "-" + sys.implementation.cache_tag + "-" + sys.platform)
    if target.is_dir():
        return str(target)
    wheelhouse = os.getenv("ENLING_WHEELHOUSE")
    if not wheelhouse or not Path(wheelhouse).is_dir():
        raise ValueError("请配置设备本地可信离线依赖目录 ENLING_WHEELHOUSE")
    with tempfile.TemporaryDirectory(dir=pack.parent) as folder:
        stage = Path(folder) / "lib"
        subprocess.run([sys.executable, "-I", "-m", "pip", "--isolated", "install",
                        "--no-index", "--only-binary=:all:", "--no-deps", "--no-compile",
                        "--find-links", str(Path(wheelhouse).resolve()), "--target", str(stage),
                        *deps], check=True, timeout=180)
        try:
            stage.rename(target)
        except OSError:
            if not target.is_dir():
                raise
    return str(target)
