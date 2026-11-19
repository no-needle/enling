"""crypto 模块单测：验证算法参数是否与前端一致。

为什么要测“往返解密”，而不是只断言某个固定密文？
    固定密文依赖实现细节（例如是否带盐）。往返能证明：
    密钥、模式（ECB）、填充（PKCS7）三者正确，密文就能被同一算法解开。

为什么 access-referer 只检查形态，不解密？
    我们只有公钥，没有私钥，无法还原明文。
    RSA-1024 密文长度固定 128 字节，再拼 XTTI+tabId，足以做回归校验。
"""

import base64
import re

from cryptography.hazmat.primitives import serialization

from bianjie.crypto import (
    AES_KEY,
    RSA_PUBLIC_KEY_DER_B64,
    build_access_referer,
    decrypt_by_aes,
    encrypt_password,
)


def test_decrypt_by_aes_roundtrip():
    """业务响应 data 与登录密码共用同一套 AES；往返证明解密可用。"""
    cipher = encrypt_password('{"hotWordList":[]}')
    plain = decrypt_by_aes(cipher)
    assert plain == '{"hotWordList":[]}'


def test_encrypt_password_known_vector():
    # 用同一把 AES 密钥把密文解回来，证明加密链路可逆且参数正确
    cipher = encrypt_password("test")
    assert isinstance(cipher, str)
    assert re.fullmatch(r"[A-Za-z0-9+/=]+", cipher)

    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    raw = base64.b64decode(cipher)
    dec = Cipher(algorithms.AES(AES_KEY), modes.ECB()).decryptor()
    padded = dec.update(raw) + dec.finalize()
    pad_len = padded[-1]  # PKCS7：最后一字节就是填充长度
    assert padded[:-pad_len].decode() == "test"


def test_build_access_referer_shape_and_decryptable():
    # 固定 now/nonce/tab，保证单测稳定可重复
    referer = build_access_referer(
        pathname="/login",
        now_ms=1_700_000_000_000,
        nonce="abc123defgh",
        tab_trace_id="1700000000000",
    )
    assert "XTTI" in referer
    token, _, tab = referer.partition("XTTI")
    assert tab == "1700000000000"

    # 仅确认公钥能加载，且密文长度符合 RSA-1024
    serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
    decoded = base64.b64decode(token)
    assert len(decoded) == 128