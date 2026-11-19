from __future__ import annotations

import os
import sys

from dotenv import load_dotenv

from .client import LoginError, WaaiClient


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
    username = _require_env("WAAI_USERNAME")
    password = _require_env("WAAI_PASSWORD")
    device_id = _require_env("WAAI_DEVICE_ID")
    domain = os.getenv("WAAI_DOMAIN", "waai.ecbis.cn").strip() or "waai.ecbis.cn"
    api_base = os.getenv("WAAI_API_BASE", "https://biprodapi.ecbis.cn/prod").strip()

    client = WaaiClient(domain=domain, api_base=api_base)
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