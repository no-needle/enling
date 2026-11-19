# Task 3 Report: BianjieClient（TDD）

## Status

**Complete.** `BianjieClient` / `LoginError` implemented; `bianjie/__init__.py` exports cleaned; tests pass.

## TDD Evidence

### RED (Step 2)

Command:

```text
python -m pytest tests/test_client.py -v
```

Output (excerpt):

```text
ERROR collecting tests/test_client.py
...
    from bianjie.client import LoginError, BianjieClient
E   ModuleNotFoundError: No module named 'waai.client'
```

Failure reason: missing `waai.client` module (expected for TDD red).

### GREEN (Step 4)

Command:

```text
python -m pytest tests/test_client.py tests/test_crypto.py -v
```

Output (excerpt):

```text
tests/test_client.py::test_login_success_stores_cookies_and_token PASSED
tests/test_client.py::test_login_failure_raises PASSED
tests/test_client.py::test_get_attaches_fresh_access_referer PASSED
tests/test_crypto.py::test_encrypt_password_known_vector PASSED
tests/test_crypto.py::test_build_access_referer_shape_and_decryptable PASSED
============================== 5 passed in 0.17s ==============================
```

## Files Changed

| File | Action |
|------|--------|
| `tests/test_client.py` | Created — 3 tests with `responses` mocks |
| `bianjie/client.py` | Created — `LoginError`, `BianjieClient` per brief |
| `bianjie/__init__.py` | Modified — direct import; removed `try/except ImportError` |

## Implementation Notes

- Login posts form-urlencoded data with `encrypt_password`, `build_access_referer` on `/login`.
- Non-zero `code` raises `LoginError` with `code`, `content`, `trace`, `body`.
- `token` property returns `_token` from JSON or `BI-token` cookie.
- `get` / `post` attach fresh `access-referer` per path.

## Commit

```text
feat: add BianjieClient login and request helpers
```

Author: `waai-dev <dev@local>`

## Out of Scope

Task 4 (CLI / README) not implemented.

## Concerns

None. Interfaces match brief exactly; no regressions in crypto tests.