"""photo/list：日期/筛选字段统一为 {value:[...]}，并带 SHORTCUTS 外壳。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
OUT = ROOT / "kwaixiaodian" / ".photo_list_out.json"
URL = "https://syt.kwaixiaodian.com/rest/business/gateway/photo/list"


def v(x) -> dict:
    return {"value": [x]}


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
        "Referer": (
            "https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail"
        ),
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
        "headers": "{}",
        "domainName": "",
    }


def main() -> int:
    s = sess()
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    cmp_end = start - timedelta(days=1)
    cmp_start = cmp_end - timedelta(days=6)
    fmt = lambda d: d.strftime("%Y%m%d")  # noqa: E731

    param = {
        "currentStartDay": v(fmt(start)),
        "currentEndDay": v(fmt(end)),
        "compareStartDay": v(fmt(cmp_start)),
        "compareEndDay": v(fmt(cmp_end)),
        "collaborateType": v("ALL"),
    }
    req_param = {
        "serviceCode": "getSytSlrColltypePhotoListServiceV2",
        "param": param,
    }

    candidates = [
        ("wrapped", wrap(req_param)),
        ("raw", req_param),
        (
            "wrapped_dash_dates",
            wrap(
                {
                    "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                    "param": {
                        "currentStartDay": v(start.isoformat()),
                        "currentEndDay": v(end.isoformat()),
                        "compareStartDay": v(cmp_start.isoformat()),
                        "compareEndDay": v(cmp_end.isoformat()),
                        "collaborateType": v("ALL"),
                    },
                }
            ),
        ),
        (
            "raw_no_compare",
            {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                "param": {
                    "currentStartDay": v(fmt(start)),
                    "currentEndDay": v(fmt(end)),
                    "collaborateType": v("ALL"),
                },
            },
        ),
    ]

    attempts = []
    success = None
    for name, body in candidates:
        resp = s.post(URL, headers=headers(), json=body, timeout=30)
        data = resp.json()
        entry = {
            "name": name,
            "result": data.get("result"),
            "code": data.get("code"),
            "msg": data.get("msg") or data.get("errorMsg") or data.get("error_msg"),
            "preview": json.dumps(data, ensure_ascii=False)[:800],
            "body": body,
        }
        attempts.append(entry)
        print(
            f"[{name}] result={entry['result']} code={entry.get('code')} "
            f"msg={entry['msg']!r}"
        )
        if data.get("result") == 1:
            success = data
            OUT.write_text(
                json.dumps(
                    {"success": success, "attempts": attempts},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(f"SUCCESS -> {OUT}")
            return 0

    OUT.write_text(
        json.dumps({"success": None, "attempts": attempts}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"failed -> {OUT}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
