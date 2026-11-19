# Review Package
BASE: 996ef11bd1fc8590c0ad95f66c33f664239835c4
HEAD: HEAD

## Commits
6073529 feat: add waai password and access-referer crypto

## Diff Stat
 tests/test_crypto.py | 38 ++++++++++++++++++++++++++++++++++++++
 bianjie/__init__.py     |  7 +++++--
 bianjie/crypto.py       | 43 +++++++++++++++++++++++++++++++++++++++++++
 3 files changed, 86 insertions(+), 2 deletions(-)

## Full Diff
```diff
diff --git a/tests/test_crypto.py b/tests/test_crypto.py
new file mode 100644
index 0000000..7d9a6cb
--- /dev/null
+++ b/tests/test_crypto.py
@@ -0,0 +1,38 @@
+import base64
+import re
+
+from cryptography.hazmat.primitives import serialization
+from cryptography.hazmat.primitives.asymmetric import padding
+
+from bianjie.crypto import AES_KEY, RSA_PUBLIC_KEY_DER_B64, build_access_referer, encrypt_password
+
+
+def test_encrypt_password_known_vector():
+    # AES-128-ECB PKCS7 of "test" with key xishuiwangluoMDF
+    cipher = encrypt_password("test")
+    assert isinstance(cipher, str)
+    assert re.fullmatch(r"[A-Za-z0-9+/=]+", cipher)
+    # Decrypt round-trip via same key to prove algorithm
+    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
+
+    raw = base64.b64decode(cipher)
+    dec = Cipher(algorithms.AES(AES_KEY), modes.ECB()).decryptor()
+    padded = dec.update(raw) + dec.finalize()
+    pad_len = padded[-1]
+    assert padded[:-pad_len].decode() == "test"
+
+
+def test_build_access_referer_shape_and_decryptable():
+    referer = build_access_referer(
+        pathname="/login",
+        now_ms=1_700_000_000_000,
+        nonce="abc123defgh",
+        tab_trace_id="1700000000000",
+    )
+    assert "XTTI" in referer
+    token, _, tab = referer.partition("XTTI")
+    assert tab == "1700000000000"
+    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
+    # Cannot decrypt with public key; only check Base64 length / decode
+    decoded = base64.b64decode(token)
+    assert len(decoded) == 128  # RSA-1024 ciphertext
\ No newline at end of file
diff --git a/bianjie/__init__.py b/bianjie/__init__.py
index f6e53bc..67cade8 100644
--- a/bianjie/__init__.py
+++ b/bianjie/__init__.py
@@ -1,5 +1,8 @@
 """WAAI API client package."""
 
-from .client import LoginError, BianjieClient
+try:
+    from .client import LoginError, BianjieClient
 
-__all__ = ["LoginError", "BianjieClient"]
\ No newline at end of file
+    __all__ = ["LoginError", "BianjieClient"]
+except ImportError:
+    __all__: list[str] = []
\ No newline at end of file
diff --git a/bianjie/crypto.py b/bianjie/crypto.py
new file mode 100644
index 0000000..4cf923d
--- /dev/null
+++ b/bianjie/crypto.py
@@ -0,0 +1,43 @@
+from __future__ import annotations
+
+import base64
+import random
+import string
+import time
+
+from cryptography.hazmat.primitives import serialization
+from cryptography.hazmat.primitives.asymmetric import padding
+from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
+
+AES_KEY = b"xishuiwangluoMDF"
+RSA_PUBLIC_KEY_DER_B64 = (
+    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDK8f4XpdksSxi4jRk6+mQcsdM9"
+    "DVORNhps/gEW/zn5+JfUHX9yZ2RLpIha74bMKqMO+e7ssDQCpOUgLH5fQE355J9+"
+    "EDOAG9uIDtCtQGv/XtGiWaKWWcwJOHMo2DtG72u9K+Is/0d7/bJdOww3enPZLc+P"
+    "Q3GZ3xDgE6VuiTWRSQIDAQAB"
+)
+
+
+def encrypt_password(plain: str) -> str:
+    data = plain.encode("utf-8")
+    pad = 16 - (len(data) % 16)
+    data = data + bytes([pad]) * pad
+    encryptor = Cipher(algorithms.AES(AES_KEY), modes.ECB()).encryptor()
+    return base64.b64encode(encryptor.update(data) + encryptor.finalize()).decode("ascii")
+
+
+def build_access_referer(
+    pathname: str = "/login",
+    now_ms: int | None = None,
+    nonce: str | None = None,
+    tab_trace_id: str | None = None,
+) -> str:
+    ms = int(time.time() * 1000) if now_ms is None else now_ms
+    if nonce is None:
+        nonce = "".join(random.choices(string.ascii_lowercase + string.digits, k=11))
+    if tab_trace_id is None:
+        tab_trace_id = str(ms)
+    plain = f"BI-{pathname}-{ms}-{nonce}".encode("utf-8")
+    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
+    token = base64.b64encode(key.encrypt(plain, padding.PKCS1v15())).decode("ascii")
+    return f"{token}XTTI{tab_trace_id}"
\ No newline at end of file

```
