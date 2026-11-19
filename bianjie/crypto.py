"""站点前端加密逻辑的 Python 复刻。

浏览器里登录时不会明文提交密码，而是：
1. 用 AES 把密码加密成 Base64 字符串，放进表单字段 password
2. 用 RSA 公钥加密一段临时串，再拼上标签页追踪 ID，做成请求头 access-referer

本模块只做这两件事。算法参数来自前端打包脚本
（WASM 不可用时的 JS 回退实现 + 写死的 RSA 公钥），
不是我们自己发明的。

知识点速览
----------
- 对称加密 AES：同一把密钥加解密。适合加密用户密码这类“内容本身”。
- 非对称加密 RSA：公钥加密、私钥解密。适合把短期随机串交给服务端校验，
  客户端拿不到私钥，无法伪造服务端侧校验结果。
- ECB 模式：按固定块独立加密，实现简单；密码这种短文本前端就是这么用的。
  生产系统更常见 CBC/GCM，这里必须对齐站点，不能“改成更安全的模式”。
- PKCS7 填充：AES 块长 16 字节，明文不够长时按规则补齐，否则无法加密。
- Base64：把二进制密文变成可放进 HTTP 表单/Header 的 ASCII 文本。
"""

from __future__ import annotations

# from __future__ import annotations：让类型注解延后求值。
# 这样可以用 `int | None` 这种写法，且注解里的名字不必在运行时立刻存在。

# ----- 标准库 -----
# base64：二进制 ↔ ASCII 文本。HTTP 表单/Header 只能安心传文本，所以密文要 Base64。
#   base64.b64encode(bytes) -> bytes（再 .decode("ascii") 成 str）
#   base64.b64decode(str|bytes) -> bytes
import base64

# random：伪随机数。这里只用 random.choices 抽 nonce，不用于密钥生成。
# （密钥/公钥都是站点写死的；nonce 只为让每次 access-referer 明文不同。）
import random

# string：常用字符表常量。string.ascii_lowercase / string.digits 用来拼 nonce 字符集。
import string

# time：时间。time.time() 返回秒（float）；乘 1000 后取整，对齐 JS 的 Date.now() 毫秒。
import time

# cryptography：Python 官方推荐的现代密码学库（替代老旧的 pycrypto）。
# hazmat（hazardous materials）是底层原语层：自己选算法/模式/填充。
# 这里必须精确复刻前端行为，所以直接用原语，而不是高层“帮你选安全默认值”的 API。
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# 前端回退 AES 密钥，源码里写死为字符串 "xishuiwangluoMDF"（刚好 16 字节 = AES-128）。
# 站点优先走 WASM；WASM 失败时用 CryptoJS + 这个密钥。我们按回退路径实现，便于纯 Python 复现。
AES_KEY = b"xishuiwangluoMDF"

# RSA 公钥的 DER 编码再 Base64。前端用 JSEncrypt.setPublicKey(该串) 加密 access-referer 明文。
# DER/PEM 都是公钥的序列化格式；这里是 DER（二进制）的 Base64 文本形态。
RSA_PUBLIC_KEY_DER_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDK8f4XpdksSxi4jRk6+mQcsdM9"
    "DVORNhps/gEW/zn5+JfUHX9yZ2RLpIha74bMKqMO+e7ssDQCpOUgLH5fQE355J9+"
    "EDOAG9uIDtCtQGv/XtGiWaKWWcwJOHMo2DtG72u9K+Is/0d7/bJdOww3enPZLc+P"
    "Q3GZ3xDgE6VuiTWRSQIDAQAB"
)


def encrypt_password(plain: str) -> str:
    """把明文密码加密成登录接口需要的 Base64 密文。

    对应前端：`encryptByAES(password)` → CryptoJS AES.encrypt(..., ECB, Pkcs7).toString()

    为什么不直接传明文？
        抓包看到的 password 形如 `RSrHqS8i0Fw2062TuNrSgA==`，说明服务端期望密文。
        用错格式会直接登录失败。

    步骤：
        1. UTF-8 编码明文
        2. PKCS7 填充到 16 字节整数倍
        3. AES-128-ECB 加密
        4. Base64 编码输出
    """
    data = plain.encode("utf-8")

    # PKCS7：缺 N 字节就补 N 个值为 N 的字节；刚好整块时再补一整块 16 个 0x10。
    # 例：长度 4 → 补 12 个 0x0C；这样解密端能根据最后一个字节知道要去掉多少填充。
    pad = 16 - (len(data) % 16)
    data = data + bytes([pad]) * pad

    # Cipher(...).encryptor()：创建加密器；update 吃数据，finalize 收尾（处理最后一块）。
    encryptor = Cipher(algorithms.AES(AES_KEY), modes.ECB()).encryptor()
    ciphertext = encryptor.update(data) + encryptor.finalize()

    # 表单字段是文本，不能直接塞原始字节，所以转 Base64。
    return base64.b64encode(ciphertext).decode("ascii")


def decrypt_by_aes(cipher_b64: str) -> str:
    """把前端/接口返回的 AES Base64 密文解成 UTF-8 明文。

    对应前端：`decryptByAES(cipher)` → CryptoJS AES.decrypt(..., ECB, Pkcs7).toString(Utf8)

    词根等 demand 接口成功时，`data` 字段往往是整段 JSON 的密文；
    调用方通常再 `json.loads(decrypt_by_aes(...))`。

    失败时抛 ValueError（非法 Base64、填充损坏等），便于上层转成业务错误。
    """
    try:
        raw = base64.b64decode(cipher_b64, validate=False)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"invalid AES ciphertext base64: {exc}") from exc

    decryptor = Cipher(algorithms.AES(AES_KEY), modes.ECB()).decryptor()
    padded = decryptor.update(raw) + decryptor.finalize()
    if not padded:
        raise ValueError("AES decrypt produced empty plaintext")

    # PKCS7：最后一字节 = 填充长度；合法范围 1..16
    pad_len = padded[-1]
    if pad_len < 1 or pad_len > 16 or padded[-pad_len:] != bytes([pad_len]) * pad_len:
        raise ValueError("invalid PKCS7 padding after AES decrypt")
    return padded[:-pad_len].decode("utf-8")


def build_access_referer(
    pathname: str = "/login",
    now_ms: int | None = None,
    nonce: str | None = None,
    tab_trace_id: str | None = None,
) -> str:
    """生成请求头 `access-referer`。

    对应前端：
        plain = `BI-{pathname}-{Date.now()}-{random}`
        token = RSA_encrypt(plain)          # Base64
        header = token + "XTTI" + tabTraceId

    为什么每次请求都要现算？
        明文里带时间戳和随机串，用来做请求侧的短期校验/追踪。
        复用旧值容易过期或被判定异常；前端也是每个请求重新生成。

    可选参数 now_ms / nonce / tab_trace_id 只为方便单测固定输入；
    真实调用全部留空，由函数内部自动生成。
    """
    # 毫秒时间戳：与 JS 的 Date.now() 对齐（Python 的 time.time() 是秒）。
    ms = int(time.time() * 1000) if now_ms is None else now_ms

    # nonce：短随机串，降低同一毫秒内碰撞；字符集对齐前端 Math.random().toString(36) 常见输出。
    if nonce is None:
        nonce = "".join(random.choices(string.ascii_lowercase + string.digits, k=11))

    # X-Tab-Trace-Id：前端存在 sessionStorage，用来区分同一浏览器里的不同标签页会话。
    # 这里没有浏览器环境，用当前毫秒时间充当即可。
    if tab_trace_id is None:
        tab_trace_id = str(ms)

    plain = f"BI-{pathname}-{ms}-{nonce}".encode("utf-8")

    # 加载 DER 公钥 → RSA PKCS#1 v1.5 加密。
    # PKCS1v15 是前端 JSEncrypt 的默认填充；不要改成 OAEP，否则服务端解不开。
    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
    token = base64.b64encode(key.encrypt(plain, padding.PKCS1v15())).decode("ascii")

    # 中间的字面量 "XTTI" 是前端拼接分隔符，必须原样保留。
    return f"{token}XTTI{tab_trace_id}"
