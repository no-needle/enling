"""按 mybricks SHORTCUTS 真实包装调用 photo/list。

真实 POST body（来自 abf72fbf 发请求逻辑）::

    {
      "reqParam": { "serviceCode": "...", "param": {...} },
      "subTenant": 1,
      "environment": ...,
      "lane": ...,
      "cookie": ...,
      "headers": "{}",
      "domainName": ""
    }
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
OUT = ROOT / "kwaixiaodian" / ".photo_list_out.json"
URL = "https://syt.kwaixiaodian.com/rest/business/gateway/photo/list"
PAGE = "https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail"


def sess() -> requests.Session:
    payload = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    s = requests.Session()
    for item in payload.get("cookies") or []:
        s.cookies.set(
            item["name"],
            item["value"],
            domain=item.get("domain") or ".kwaixiaodian.com",
            path="/",
        )
    return s


def headers() -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Content-Type": "application/json;charset=UTF-8",
        "Origin": "https://syt.kwaixiaodian.com",
        "Referer": PAGE,
        "kpn": "KWAIXIAODIAN",
        "kpf": "PC_WEB",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
        ),
    }


def wrap(req_param: dict) -> dict:
    return {
        "reqParam": req_param,
        "subTenant": 1,
        "environment": None,
        "lane": None,
        "cookie": None,
        "headers": "{}",
        "domainName": "",
    }


def main() -> int:
    s = sess()
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    start_s, end_s = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")

    # 先验证包装：listBigPromotion 用同样外壳
    promo = wrap({})
    r0 = s.post(
        "https://syt.kwaixiaodian.com/rest/business/gateway/common/listBigPromotion",
        headers=headers(),
        json=promo,
        timeout=30,
    )
    print("promo wrap", r0.status_code, r0.text[:200])

    collab_keys = [
        "ALL",
        "all",
        "1",
        "2",
        "0",
        "COOP",
        "COOPERATION",
        "SELF",
        "SELLER",
        "PROMOTER",
        "达人合作",
        "商家自营",
    ]
    attempts = []
    success = None
    for key in collab_keys:
        req_param = {
            "serviceCode": "getSytSlrColltypePhotoListServiceV2",
            "param": {
                "currentStartDay": start_s,
                "currentEndDay": end_s,
                "collaborateType": {"value": [key]},
            },
        }
        body = wrap(req_param)
        resp = s.post(URL, headers=headers(), json=body, timeout=30)
        data = resp.json()
        entry = {
            "key": key,
            "result": data.get("result"),
            "errorMsg": data.get("errorMsg") or data.get("error_msg"),
            "preview": json.dumps(data, ensure_ascii=False)[:500],
            "body": body,
        }
        attempts.append(entry)
        print(f"key={key!r} result={entry['result']} err={entry['errorMsg']!r}")
        if data.get("result") == 1 and data.get("data"):
            success = data
            break

    # 再试 formateParams 常见字段扩展
    if success is None:
        extras = [
            {
                "currentStartDay": start_s,
                "currentEndDay": end_s,
                "ratioType": "Wow",
                "collaborateType": {"value": ["ALL"]},
            },
            {
                "currentStartDay": start_s,
                "currentEndDay": end_s,
                "timeRange": "SEVEN_DAY",
                "collaborateType": {"value": ["ALL"]},
            },
            {
                "currentStartDay": start.isoformat(),
                "currentEndDay": end.isoformat(),
                "collaborateType": {"value": ["ALL"]},
            },
        ]
        for param in extras:
            body = wrap(
                {
                    "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                    "param": param,
                }
            )
            data = s.post(URL, headers=headers(), json=body, timeout=30).json()
            entry = {
                "param": param,
                "result": data.get("result"),
                "errorMsg": data.get("errorMsg") or data.get("error_msg"),
                "preview": json.dumps(data, ensure_ascii=False)[:500],
                "body": body,
            }
            attempts.append(entry)
            print(f"extra result={entry['result']} err={entry['errorMsg']!r}")
            if data.get("result") == 1:
                success = data
                break

    OUT.write_text(
        json.dumps(
            {
                "url": URL,
                "range": [start_s, end_s],
                "success": success,
                "attempts": attempts,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"wrote {OUT} success={success is not None}")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
