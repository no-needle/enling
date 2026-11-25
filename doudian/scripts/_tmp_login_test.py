# -*- coding: utf-8 -*-
"""临时登录联调脚本（测完可删）。"""

from __future__ import annotations

from common.envload import load_envs

load_envs("doudian")

from doudian import DoudianPublishBrowser, ensure_login
from doudian.browser.login import BrowserLoginError


def main() -> int:
    print("start_login_test")
    browser = DoudianPublishBrowser(sync_from_daily=False)
    try:
        browser.open()
        result = ensure_login(browser, shop="哇爱昶安母婴专卖店")
        pl = result.get("phone_login") or {}
        ash = pl.get("account_shop") or {}
        ss = result.get("shop_switch") or {}
        print(
            "LOGIN_OK",
            {
                "branch": result.get("branch"),
                "final_url": (result.get("final_url") or "")[:160],
                "cookie_count": result.get("cookie_count"),
                "phone_login": {
                    "attempted": pl.get("attempted"),
                    "sent_code": pl.get("sent_code"),
                    "code_filled": pl.get("code_filled"),
                    "clicked_login": pl.get("clicked_login"),
                    "account_shop_mode": ash.get("mode"),
                    "account_shop_skipped": ash.get("skipped"),
                    "account_shop_matched": (ash.get("matched") or "")[:40],
                    "account_shop_error": (pl.get("account_shop_error") or "")[:200],
                    "error": (pl.get("error") or "")[:240],
                    "reason": pl.get("reason"),
                },
                "shop_switch": {
                    "switched": ss.get("switched"),
                    "via": ss.get("via"),
                    "current": (ss.get("current") or "")[:40],
                    "previous": (ss.get("previous") or "")[:40],
                },
            },
        )
        return 0
    except BrowserLoginError as exc:
        print("LOGIN_FAIL", str(exc)[:1200])
        return 1
    except Exception as exc:  # noqa: BLE001
        print("LOGIN_ERROR", type(exc).__name__, str(exc)[:1200])
        return 1
    finally:
        try:
            browser.close()
        except Exception:  # noqa: BLE001
            pass
        print("done")


if __name__ == "__main__":
    raise SystemExit(main())
