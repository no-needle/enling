"""按前端 serviceCode 形态调用 photo/list，并把成功结果落盘。"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
OUT = ROOT / "kwaixiaodian" / ".photo_list_out.json"
URL = "https://syt.kwaixiaodian.com/rest/business/gateway/photo/list"
PAGE = "https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail"


def load_session() -> requests.Session:
    payload = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    sess = requests.Session()
    for item in payload.get("cookies") or []:
        sess.cookies.set(
            item["name"],
            item["value"],
            domain=item.get("domain") or ".kwaixiaodian.com",
            path="/",
        )
    return sess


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


def day_range(days: int = 7) -> tuple[str, str]:
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    return start.isoformat().replace("-", ""), end.isoformat().replace("-", "")


def main() -> int:
    sess = load_session()
    start, end = day_range(7)
    start_dash = f"{start[:4]}-{start[4:6]}-{start[6:]}"
    end_dash = f"{end[:4]}-{end[4:6]}-{end[6:]}"

    # 协作类型 activeKey 常见枚举：先盲试几个
    collab_keys = ["ALL", "all", "1", "2", "0", "COOPERATION", "SELF", ""]

    bodies: list[dict] = []
    for key in collab_keys:
        param = {
            "currentStartDay": start,
            "currentEndDay": end,
            "collaborateType": {"value": [key]} if key != "" else {"value": []},
        }
        bodies.append(
            {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                "param": param,
            }
        )
        bodies.append(
            {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                "param": {
                    **param,
                    "currentStartDay": start_dash,
                    "currentEndDay": end_dash,
                },
            }
        )
        # 有的网关直接摊平
        bodies.append(
            {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                **param,
            }
        )

    # 再试时间字段别名
    bodies.extend(
        [
            {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                "param": {
                    "startDay": start,
                    "endDay": end,
                    "collaborateType": {"value": ["ALL"]},
                },
            },
            {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                "param": {
                    "beginDate": start_dash,
                    "endDate": end_dash,
                    "collaborateType": {"value": [1]},
                },
            },
            {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                "param": {
                    "timeRange": "SEVEN_DAY",
                    "collaborateType": {"value": ["ALL"]},
                },
            },
        ]
    )

    attempts = []
    success = None
    for i, body in enumerate(bodies):
        resp = sess.post(URL, headers=headers(), json=body, timeout=30)
        try:
            data = resp.json()
        except Exception:
            data = {"raw": resp.text[:500]}
        entry = {
            "i": i,
            "status": resp.status_code,
            "body": body,
            "result": data.get("result") if isinstance(data, dict) else None,
            "errorMsg": (
                data.get("errorMsg") or data.get("error_msg") if isinstance(data, dict) else None
            ),
            "preview": json.dumps(data, ensure_ascii=False)[:400],
        }
        attempts.append(entry)
        print(
            f"[{i}] result={entry['result']} err={entry['errorMsg']!r} "
            f"body_keys={list(body.keys())}"
        )
        if isinstance(data, dict) and data.get("result") == 1:
            success = data
            break
        # 参数错误通常不是 500 内部繁忙；记录不同错误便于收敛
        if entry["errorMsg"] and entry["errorMsg"] != "内部系统繁忙":
            print("  interesting error, keep going")

    report = {
        "url": URL,
        "date_range": {"start": start, "end": end},
        "success": success,
        "attempts": attempts,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT} success={success is not None}")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
