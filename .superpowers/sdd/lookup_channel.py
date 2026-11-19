"""临时：查渠道类目 / 带 isAuth 的类目搜索。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bianjie.client import BianjieClient
from bianjie.demand import DEFAULT_PLUGS_BASE
from bianjie.crypto import decrypt_by_aes


def show(label: str, body: dict) -> None:
    code = body.get("code")
    data = body.get("data")
    print(f"=== {label} code={code} type={type(data).__name__} ===")
    if isinstance(data, str):
        try:
            data = json.loads(decrypt_by_aes(data))
            print("(decrypted)")
        except Exception:
            data = data[:120] + "..."
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if len(text) > 4000:
        text = text[:4000] + "\n...truncated..."
    print(text)


def main() -> int:
    client = BianjieClient()
    client.load_session(ROOT / ".bianjie_session.json")
    base = DEFAULT_PLUGS_BASE

    trials = [
        ("/category/getChannelListByPlugin", {"platform": "DY"}),
        ("/category/getChannelListByPlugin", {"platform": "DYNEW"}),
        ("/category/getChannelListByPlugin", {"platformType": "DY"}),
        ("/category/searchCategoryByCateName", {"cateName": "安心裤", "platform": "DY", "isAuth": "true"}),
        ("/category/searchCategoryByCateName", {"cateName": "安心裤", "platform": "DY", "isAuth": True}),
        ("/category/searchCategoryByCateName", {"cateName": "安心裤", "platform": "TX"}),
        ("/category/searchCategoryByCateName", {"cateName": "安睡裤", "platform": "TX"}),
        ("/category/categoryFirstList", {"platform": "DY"}),
        ("/category/searchDyRankGoodsCateByCateName", {"cateName": "安心裤", "platform": "DY"}),
        ("/category/searchSoaringGoodsCateByCateName", {"cateName": "安心裤", "platform": "DY"}),
    ]
    for path, params in trials:
        resp = client.get(path, params=params, base_url=base)
        show(f"GET {path} {params}", resp.json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
