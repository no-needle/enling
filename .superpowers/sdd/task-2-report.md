# Task 2 Report: crypto 模块（TDD）

## Status

**DONE**

## TDD 证据

### RED（Step 2）

```
$env:PYTHONPATH="d:\spider\p1"; python -m pytest tests/test_crypto.py -v
============================= test session starts =============================
...
E   ModuleNotFoundError: No module named 'waai.crypto'
ERROR tests/test_crypto.py
```

在创建 `bianjie/crypto.py` 之前，收集阶段因缺少 `waai.crypto` 失败，符合 brief 预期。

### GREEN（Step 4）

```
tests/test_crypto.py::test_encrypt_password_known_vector PASSED          [ 50%]
tests/test_crypto.py::test_build_access_referer_shape_and_decryptable PASSED [100%]
============================== 2 passed in 0.06s ==============================
```

## 实现内容

1. **tests/test_crypto.py** — 与 brief Step 1 代码块一致：AES 往返解密断言、`build_access_referer` 形状与 RSA-1024 密文长度断言。
2. **bianjie/crypto.py** — 与 brief Step 3 代码块一致：`AES_KEY`、`RSA_PUBLIC_KEY_DER_B64`、`encrypt_password`、`build_access_referer`。
3. **bianjie/__init__.py**（Task 2 附属修复）— 对 `.client` 使用 `try/except ImportError`，在 Task 3 之前允许 `from bianjie.crypto import ...` 而不因缺失 `client` 在包初始化时失败。

未实现 `client` / `cli`。

## Git 提交

- **Subject:** `feat: add waai password and access-referer crypto`
- **纳入文件:** `bianjie/crypto.py`, `tests/test_crypto.py`, `bianjie/__init__.py`

## 变更文件清单

| 文件 | 操作 |
|------|------|
| `tests/test_crypto.py` | 新建 |
| `bianjie/crypto.py` | 新建 |
| `bianjie/__init__.py` | 修改（惰性 client 导入） |

## 自检

- [x] 测试先于实现编写，RED 后再 GREEN
- [x] 实现与 brief 代码块一致
- [x] 2/2 测试通过（`PYTHONPATH=d:\spider\p1`）
- [x] 范围外无 client/cli
- [x] `__init__.py` 修复已记入本报告

## Concerns

- 测试中 `from cryptography.hazmat.primitives.asymmetric import padding` 未使用（与 brief 一致，可保留至后续需要私钥解密测试时再删）。
- Task 3 恢复 `client` 后，`__init__.py` 的 `except ImportError` 分支在正常安装下不再触发，可保留以兼容部分导入路径。