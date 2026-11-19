"""临时：用已有 Session 按类目名搜索 DY 类目 ID。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bianjie.client import BianjieClient
from bianjie.demand import DEFAULT_PLUGS_BASE

NAMES = ["安睡裤", "安心裤", "安睡裤/安心裤"]


def main() -> int:
    client = BianjieClient()
    session_path = ROOT / ".bianjie_session.json"
    if not session_path.exists():
        print("missing session", file=sys.stderr)
        return 1
    client.load_session(session_path)

    paths = [
        "/category/searchDyRankGoodsCateByCateName",
        "/category/searchCategoryByCateName",
        "/category/searchDyGoodsTrendCateByCateName",
    ]
    # 补全可能被截断的 path
    # dump 里有 searchDyGoodsTren...
    for name in NAMES:
        for path in paths:
            for base in (DEFAULT_PLUGS_BASE, client.api_base):
                try:
                    resp = client.get(
                        path,
                        params={"cateName": name, "platform": "DY"},
                        base_url=base,
                    )
                    body = resp.json()
                except Exception as e:
                    print(f"ERR {base} {path} name={name!r}: {e}")
                    continue
                code = body.get("code")
                data = body.get("data")
                print(
                    f"--- {base} {path} name={name!r} code={code} "
                    f"data_type={type(data).__name__} ---"
                )
                preview = data
                if isinstance(data, str) and len(data) > 80:
                    preview = data[:80] + "..."
                print(json.dumps(preview, ensure_ascii=False, indent=2)[:2000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
