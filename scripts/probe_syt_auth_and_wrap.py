"""探测 SYT 鉴权接口，并尝试多种网关包装体 + 常见安全头。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
OUT = ROOT / "kwaixiaodian" / ".photo_list_auth_probe.json"
PAGE = "https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail"


def load() -> tuple[requests.Session, dict]:
    payload = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    sess = requests.Session()
    for item in payload.get("cookies") or []:
        sess.cookies.set(
            item["name"],
            item["value"],
            domain=item.get("domain") or ".kwaixiaodian.com",
            path="/",
        )
    return sess, payload


def base_headers() -> dict[str, str]:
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


def summarize(resp: requests.Response) -> dict:
    try:
        data = resp.json()
    except Exception:
        return {"status": resp.status_code, "text": resp.text[:300]}
    return {
        "status": resp.status_code,
        "result": data.get("result"),
        "errorMsg": data.get("errorMsg") or data.get("error_msg"),
        "keys": sorted(data.keys()) if isinstance(data, dict) else None,
        "data_type": type(data.get("data")).__name__ if isinstance(data, dict) else None,
        "data_preview": json.dumps(data.get("data"), ensure_ascii=False)[:240]
        if isinstance(data, dict)
        else None,
        "preview": json.dumps(data, ensure_ascii=False)[:360],
    }


def main() -> None:
    sess, payload = load()
    h = base_headers()
    report: dict = {"cookie_names": [c["name"] for c in payload["cookies"]], "calls": []}

    # 常见“我是谁 / 店铺信息”类接口
    for path, body in [
        ("/rest/business/gateway/common/conf", {}),
        ("/rest/infra/account/info", {}),
        ("/rest/business/gateway/seller/info", {}),
        ("/rest/business/gateway/account/info", {}),
        ("/gateway/pc/biz/account/login/account/info", {}),
        ("/rest/business/gateway/photo/list", {}),
    ]:
        url = "https://syt.kwaixiaodian.com" + path
        r = sess.post(url, headers=h, json=body, timeout=30)
        entry = {"path": path, "body": body, **summarize(r)}
        report["calls"].append(entry)
        print(
            path,
            entry.get("result"),
            entry.get("errorMsg"),
            entry.get("data_preview") or entry.get("text") or entry.get("preview"),
        )

    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    start_s, end_s = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    param = {
        "currentStartDay": start_s,
        "currentEndDay": end_s,
        "collaborateType": {"value": ["ALL"]},
    }
    wrappers = [
        {"serviceCode": "getSytSlrColltypePhotoListServiceV2", "param": param},
        {
            "apiCode": "slimCollaborationDetail_photoList",
            "serviceCode": "getSytSlrColltypePhotoListServiceV2",
            "param": param,
        },
        {
            "code": "photoList",
            "serviceCode": "getSytSlrColltypePhotoListServiceV2",
            "param": param,
        },
        {
            "request": {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                "param": param,
            }
        },
        {
            "params": {
                "serviceCode": "getSytSlrColltypePhotoListServiceV2",
                "param": param,
            }
        },
        # mybricks / shortcuts 偶发扁平 service + args
        {
            "service": "getSytSlrColltypePhotoListServiceV2",
            "args": [param],
        },
    ]

    url = "https://syt.kwaixiaodian.com/rest/business/gateway/photo/list"
    for body in wrappers:
        r = sess.post(url, headers=h, json=body, timeout=30)
        entry = {"kind": "wrapper", "body": body, **summarize(r)}
        report["calls"].append(entry)
        print("wrap", entry["result"], entry.get("errorMsg"), list(body.keys()))

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
