### Task 4: CLI、README、端到端自检

**Files:**
- Create: `bianjie/cli.py`
- Create: `README.md`

**Interfaces:**
- Consumes: `BianjieClient`、`LoginError`；环境变量 `BIANJIE_USERNAME`、`BIANJIE_PASSWORD`、`BIANJIE_DEVICE_ID`、`BIANJIE_DOMAIN`、`BIANJIE_API_BASE`
- Produces: `main() -> int`；`python -m bianjie` 可运行

- [ ] **Step 1: 实现 `bianjie/cli.py`**

```python
from __future__ import annotations

import os
import sys

from dotenv import load_dotenv

from .client import LoginError, BianjieClient


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"missing required env: {name}")
    return value


def _mask_token(token: str | None) -> str:
    if not token:
        return "(none)"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-6:]}"


def main() -> int:
    load_dotenv()
    username = _require_env("BIANJIE_USERNAME")
    password = _require_env("BIANJIE_PASSWORD")
    device_id = _require_env("BIANJIE_DEVICE_ID")
    domain = os.getenv("BIANJIE_DOMAIN", "waai.ecbis.cn").strip() or "waai.ecbis.cn"
    api_base = os.getenv("BIANJIE_API_BASE", "https://biprodapi.ecbis.cn/prod").strip()

    client = BianjieClient(domain=domain, api_base=api_base)
    try:
        body = client.login(username, password, device_id)
    except LoginError as exc:
        print(f"login failed code={exc.code} content={exc.content} trace={exc.trace}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"login error: {exc}", file=sys.stderr)
        return 1

    print(
        "login ok "
        f"code={body.get('code')} domain={body.get('domain')} "
        f"trace={body.get('trace')} token={_mask_token(client.token)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 2: 写 `README.md`**

```markdown
# 边界BI（bianjie）Client

Python 客户端：模拟 `waai.ecbis.cn` 登录，并复用 Cookie 请求业务接口。

## 安装

```bash
python -m pip install -r requirements.txt
cp .env.example .env
```

在 `.env` 填入：

- `BIANJIE_USERNAME` 账号
- `BIANJIE_PASSWORD` 明文密码
- `BIANJIE_DEVICE_ID` 浏览器 `localStorage.__ignore_device_id` 或抓包值

## 登录自检

```bash
python -m bianjie
```

## 代码调用

```python
from bianjie import BianjieClient

client = BianjieClient()
client.login(username, password, device_id)
resp = client.get("/auth/info")
print(resp.json())
```
```

- [ ] **Step 3: 跑单元测试**

Run: `python -m pytest -v`  
Expected: 全部 PASS

- [ ] **Step 4: 本地登录自检（需用户已配置 `.env`）**

Run: `python -m bianjie`  
Expected: 打印 `login ok code=0 ...`；若未配置 `.env`，打印 `missing required env: ...` 并退出码非 0

- [ ] **Step 5: Commit（可选）**

```bash
git add bianjie/cli.py README.md
git commit -m "feat: add waai login CLI and README"
```

---

## Spec Coverage Checklist

| Spec 项 | Task |
|---------|------|
| AES 密码加密 | Task 2 |
| RSA access-referer | Task 2 |
| Session 登录 + Cookie | Task 3 |
| get/post 封装 | Task 3 |
| `.env` 配置 + CLI | Task 1 + 4 |
| `.gitignore` / `.env.example` / README | Task 1 + 4 |
| 不提交真实凭据 | Task 1 `.gitignore` |
| LoginError | Task 3 |

## Self-Review Notes

- 无 TBD/TODO 占位
- 接口名在 Task 2/3/4 间一致：`encrypt_password`、`build_access_referer`、`BianjieClient.login/get/post`
- 首版不做抓包密文兜底（与 spec「首版不做」一致）
