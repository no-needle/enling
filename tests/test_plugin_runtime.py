"""临时生成测试密钥，验证发布、执行和签名失败路径。"""
from pathlib import Path
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
import enling_plugins as pkg
import enling_runtime as runtime


def test_sign(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    private, public = tmp_path/"private", tmp_path/"public"
    private.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    public.write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setenv("ENLING_PLUGIN_HOME", str(tmp_path/"worker"))
    monkeypatch.setenv("ENLING_PLUGIN_PUBLIC_KEY", str(public))
    pack = pkg.build(Path(__file__).resolve().parents[1]/"applications/order_summary", tmp_path)
    with pytest.raises(ValueError):
        pkg.inspect_package(pack)
    signed = runtime.sign(pack, private, tmp_path/"signed")
    data = signed.read_bytes()
    pkg.install(str(signed), pkg.digest(data))
    assert pkg.execute("plugin_order_summary", {})["ok"]
    signed.write_bytes(b"X"+data[1:])
    with pytest.raises(ValueError):
        runtime.verify(signed)
    public.write_bytes(Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    with pytest.raises(ValueError):
        pkg.execute("plugin_order_summary", {})


def test_no_activation_without_wheels(tmp_path, monkeypatch):
    monkeypatch.setenv("ENLING_PLUGIN_HOME", str(tmp_path/"worker"))
    monkeypatch.delenv("ENLING_WHEELHOUSE", raising=False)
    pack = pkg.build(Path(__file__).resolve().parents[1]/"applications/tmall_image_check",tmp_path)
    with pytest.raises(ValueError, match="ENLING_WHEELHOUSE"):
        pkg.install(str(pack),pkg.digest(pack.read_bytes()))
    assert not pkg.installed()
    with pytest.raises(ValueError):
        runtime.requirements({"dependencies":["--index-url"]})
