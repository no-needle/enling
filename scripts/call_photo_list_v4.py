"""继续收敛 photo/list：YYYY-MM-DD value 形态 + 分页/对比字段组合。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
OUT = ROOT / "kwaixiaodian" / ".photo_list_out.json"
URL = "https://syt.kwaixiaodian.com/rest/business/gateway/photo/list"


def v(x):
    return {"value": [x]}


def main() -> int:
    payload = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    s = requests.Session()
    for item in payload["cookies"]:
        s.cookies.set(
            item["name"],
            item["value"],
            domain=item.get("domain") or ".kwaixiaodian.com",
            path="/",
        )
    h = {
        "Accept": "application/json",
        "Content-Type": "application/json;charset=UTF-8",
        "Origin": "https://syt.kwaixiaodian.com",
        "Referer": (
            "https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail"
        ),
        "kpn": "KWAIXIAODIAN",
        "kpf": "PC_WEB",
    }
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    cmp_end = start - timedelta(days=1)
    cmp_start = cmp_end - timedelta(days=6)

    base = {
        "currentStartDay": v(start.isoformat()),
        "currentEndDay": v(end.isoformat()),
        "compareStartDay": v(cmp_start.isoformat()),
        "compareEndDay": v(cmp_end.isoformat()),
        "collaborateType": v("ALL"),
    }
    variants = [
        base,
        {**base, "pageNum": 1, "pageSize": 20},
        {**base, "page": v(1), "pageSize": v(20)},
        {**base, "currentPage": 1, "pageSize": 10},
        {**base, "offset": 0, "limit": 20},
        {**base, "cursor": "", "count": 20},
        {
            **base,
            "promoterId": None,
            "itemId": None,
        },
    ]

    attempts = []
    success = None
    for i, param in enumerate(variants):
        for shape_name, body in [
            (
                "raw",
                {
                    "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                    "param": param,
                },
            ),
            (
                "wrap",
                {
                    "reqParam": {
                        "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                        "param": param,
                    },
                    "subTenant": 1,
                    "headers": "{}",
                    "domainName": "",
                },
            ),
        ]:
            resp = s.post(URL, headers=h, json=body, timeout=30)
            data = resp.json()
            entry = {
                "i": i,
                "shape": shape_name,
                "result": data.get("result"),
                "code": data.get("code"),
                "msg": data.get("msg") or data.get("errorMsg") or data.get("error_msg"),
                "data_preview": json.dumps(data.get("data"), ensure_ascii=False)[:400],
                "preview": json.dumps(data, ensure_ascii=False)[:500],
                "param": param,
            }
            attempts.append(entry)
            print(
                f"[{i}/{shape_name}] result={entry['result']} "
                f"code={entry.get('code')} msg={entry['msg']!r} "
                f"data={entry['data_preview'][:80]}"
            )
            if data.get("result") == 1 and data.get("data"):
                success = data

    OUT.write_text(
        json.dumps(
            {"success": success, "attempts": attempts},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("wrote", OUT, "success", success is not None)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
