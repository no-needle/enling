from __future__ import annotations

import base64
import random
import string
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

AES_KEY = b"xishuiwangluoMDF"
RSA_PUBLIC_KEY_DER_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDK8f4XpdksSxi4jRk6+mQcsdM9"
    "DVORNhps/gEW/zn5+JfUHX9yZ2RLpIha74bMKqMO+e7ssDQCpOUgLH5fQE355J9+"
    "EDOAG9uIDtCtQGv/XtGiWaKWWcwJOHMo2DtG72u9K+Is/0d7/bJdOww3enPZLc+P"
    "Q3GZ3xDgE6VuiTWRSQIDAQAB"
)


def encrypt_password(plain: str) -> str:
    data = plain.encode("utf-8")
    pad = 16 - (len(data) % 16)
    data = data + bytes([pad]) * pad
    encryptor = Cipher(algorithms.AES(AES_KEY), modes.ECB()).encryptor()
    return base64.b64encode(encryptor.update(data) + encryptor.finalize()).decode("ascii")


def build_access_referer(
    pathname: str = "/login",
    now_ms: int | None = None,
    nonce: str | None = None,
    tab_trace_id: str | None = None,
) -> str:
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    if nonce is None:
        nonce = "".join(random.choices(string.ascii_lowercase + string.digits, k=11))
    if tab_trace_id is None:
        tab_trace_id = str(ms)
    plain = f"BI-{pathname}-{ms}-{nonce}".encode("utf-8")
    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
    token = base64.b64encode(key.encrypt(plain, padding.PKCS1v15())).decode("ascii")
    return f"{token}XTTI{tab_trace_id}"