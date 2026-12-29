# -*- coding: utf-8 -*-
"""影刀可复制：抖店登录后 / 定时保活时，把浏览器 Cookie 同步到本仓 Session。

对照
----
影刀「全渠道登录指令」process8 负责手机号、短信、滑块、选店；
本脚本只做 CDP → ``.doudian_session.json``（与 ``python -m doudian session …`` 同源）。

用法（影刀「执行 Python」节点）
--------------------------------
1. 改下方 ``REPO_ROOT`` / ``CDP_URL`` / ``MODE``。
2. 影刀浏览器需已开远程调试，或 ``CDP_URL`` 指向可 connect_over_cdp 的地址。
3. ``MODE``：
   - ``sync-once``：登完立刻拉一次 Cookie（不导航）
   - ``ensure-login``：轮询直到出现 sessionid（可与 process8 并行）
   - ``keepalive``：打开/刷新商家首页后同步，并可选探活 ``__token``

标准库
------
"""

from __future__ import annotations

# json：打印摘要。
import json

# os：可写环境变量兜底。
import os

# sys：把仓库根加入 path。
import sys

# Path：定位仓库。
from pathlib import Path

# ---------------------------------------------------------------------------
# 一、配置区（影刀改这里）
# ---------------------------------------------------------------------------

REPO_ROOT = Path(r"d:\spider\p1")
# 影刀/调试 Chrome 的 CDP，例如 http://127.0.0.1:9222
CDP_URL = os.getenv("DOUDIAN_CHROME_CDP", "http://127.0.0.1:9222").strip()
# sync-once | ensure-login | keepalive
MODE = "sync-once"

HOME_URL = "https://fxg.jinritemai.com/ffa/mshop/homepage/index"
# ensure-login 专用
TIMEOUT_SEC = 180.0
POLL_SEC = 3.0
# keepalive 时是否探活 __token
REFRESH_FX_TOKEN = True

# ---------------------------------------------------------------------------
# 二、执行
# ---------------------------------------------------------------------------

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 复用设备会话位置，防止同步工具在仓库根重新创建旧业务目录。
from doudian.client import DEFAULT_SESSION_PATH as SESSION_FILE
from doudian.browser.login import (  # noqa: E402
    BrowserLoginError,
    ensure_browser_login,
    keepalive_browser_session,
    sync_session_from_cdp_once,
)


def main() -> int:
    """按 MODE 同步 Session；成功打印 JSON 摘要，失败非 0。"""
    try:
        if MODE == "sync-once":
            summary = sync_session_from_cdp_once(
                cdp_url=CDP_URL,
                session_path=SESSION_FILE,
            )
        elif MODE == "ensure-login":
            summary = ensure_browser_login(
                cdp_url=CDP_URL,
                session_path=SESSION_FILE,
                home_url=HOME_URL,
                timeout_sec=TIMEOUT_SEC,
                poll_sec=POLL_SEC,
                navigate=True,
            )
        elif MODE == "keepalive":
            summary = keepalive_browser_session(
                cdp_url=CDP_URL,
                session_path=SESSION_FILE,
                home_url=HOME_URL,
                refresh_fx_token=REFRESH_FX_TOKEN,
            )
        else:
            print(f"unknown MODE={MODE!r}，请用 sync-once|ensure-login|keepalive")
            return 2
    except BrowserLoginError as exc:
        print(f"yingdao_sync_session failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
