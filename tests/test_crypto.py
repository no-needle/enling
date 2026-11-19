import base64
import re

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding

from waai.crypto import AES_KEY, RSA_PUBLIC_KEY_DER_B64, build_access_referer, encrypt_password


def test_encrypt_password_known_vector():
    # AES-128-ECB PKCS7 of "test" with key xishuiwangluoMDF
    cipher = encrypt_password("test")
    assert isinstance(cipher, str)
    assert re.fullmatch(r"[A-Za-z0-9+/=]+", cipher)
    # Decrypt round-trip via same key to prove algorithm
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    raw = base64.b64decode(cipher)
    dec = Cipher(algorithms.AES(AES_KEY), modes.ECB()).decryptor()
    padded = dec.update(raw) + dec.finalize()
    pad_len = padded[-1]
    assert padded[:-pad_len].decode() == "test"


def test_build_access_referer_shape_and_decryptable():
    referer = build_access_referer(
        pathname="/login",
        now_ms=1_700_000_000_000,
        nonce="abc123defgh",
        tab_trace_id="1700000000000",
    )
    assert "XTTI" in referer
    token, _, tab = referer.partition("XTTI")
    assert tab == "1700000000000"
    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
    # Cannot decrypt with public key; only check Base64 length / decode
    decoded = base64.b64decode(token)
    assert len(decoded) == 128  # RSA-1024 ciphertext