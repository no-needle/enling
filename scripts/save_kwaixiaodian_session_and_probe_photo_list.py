"""兼容入口：Cookie → Session（转调包内 session_import）。

用法::

    set KWAIXIAODIAN_COOKIE=did=...; kshop.api_st=...; ...
    python scripts/save_kwaixiaodian_session_and_probe_photo_list.py

或::

    python scripts/save_kwaixiaodian_session_and_probe_photo_list.py --cookie "did=..."
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kwaixiaodian.session.import_cookies import (  # noqa: E402
    SessionImportError,
    import_cookie_header,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="保存快手小店 Cookie Session")
    parser.add_argument("--cookie", default="", help="完整 Cookie 头")
    args = parser.parse_args()
    header = (args.cookie or os.getenv("KWAIXIAODIAN_COOKIE", "")).strip()
    if not header:
        print(
            "请通过 --cookie 或环境变量 KWAIXIAODIAN_COOKIE 传入 Cookie",
            file=sys.stderr,
        )
        return 1
    try:
        path, payload = import_cookie_header(header)
    except SessionImportError as exc:
        print(f"import failed: {exc}", file=sys.stderr)
        return 1
    print(f"saved -> {path} cookies={len(payload.get('cookies') or [])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
