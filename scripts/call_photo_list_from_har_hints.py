"""按浏览器成功请求的头信息重放 photo/list，并枚举 ~423 字节 body。"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
OUT = ROOT / "kwaixiaodian" / ".photo_list_out.json"
URL = "https://syt.kwaixiaodian.com/rest/business/gateway/photo/list"
TARGET_LEN = 423


def v(x):
    return {"value": [x]}


def main() -> None:
    payload = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    # 用用户最新 Cookie 覆盖（与本次 HAR 头一致）
    cookie = (
        "weblogger_did=web_438546885904855F; "
        "did=web_8fhlcyniwsfifn5lts83g1lwu3b2yspu; "
        "kwpsecproductname=kwaishop-seller-login-pc; "
        "wid=96906323586834971; "
        "bUserId=1000506370974; "
        "userId=140000103190691; "
        "kwfv1=PnGU+9+Y8008S+nH0U+0mjPf8fP08f+98f+nLlwnrIP9+Sw/ZFGfzY+eGlGf+f+e4SGfbYP0QfGnLFwBLU80mYG9QDPBpY+BLl8nQYGn+jGfPI+080+0cAG0m0PBr9wB8SGAzYP/b08B8fG0cE8/Z9+nL9G0QDP9Pl+fz0PerA8/H=; "
        "kshop.api_st=Cgxrc2hvcC5hcGkuc3QSoAGHvOBchF3-CS5ScMVCIr-ec6SVjqHKYDKw7L8e4rUMUVVAfHdZzISQkWCFn3-EvL0QAX3_xL3A_N9JqgXAVF0hOYIKgXyjv0XwG0m3iUtZT7xc_xZrtJhDdlnDMT97qDZP665b6iRiwkpR3fZXYkutcKkchjnOO2mBWKFkZmYh11bsfeH9XVSpqtYFrq-INL1XDDqFaTlfPn-Y02YTTNzYGhJiB9qM-UjBfFTviH8aGlt77Y4iIAnVLwpZrIQG_MKvcKpD3FRzrvsoPcR1HWXiYpUUK3OXKAUwAQ; "
        "kshop.api_ph=0d43fa7e2456c24d2692c4c49bf70eac9513"
    )
    # 仍写回 session，便于后续脚本
    from common.browser.cookies import parse_cookie_header

    cookies = parse_cookie_header(cookie, default_domain=".kwaixiaodian.com")
    payload = {
        "domain": "syt.kwaixiaodian.com",
        "api_base": "https://syt.kwaixiaodian.com",
        "token": next(c["value"] for c in cookies if c["name"] == "kshop.api_st"),
        "cookies": cookies,
        "meta": {"source": "browser-har-headers", "token_cookie_name": "kshop.api_st"},
    }
    SESSION_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    s = requests.Session()
    for c in cookies:
        s.cookies.set(c["name"], c["value"], domain=".kwaixiaodian.com", path="/")

    # 对齐浏览器头（含 trace-id）
    import time

    ts = int(time.time() * 1000)
    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "origin": "https://syt.kwaixiaodian.com",
        "referer": "https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail",
        "kpf": "PC_WEB",
        "kpn": "KWAIXIAODIAN",
        "trace-id": f"1.0.0.{ts}.13",
        "user-agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
        ),
        "sec-ch-ua": '"Not-A.Brand";v="99", "Google Chrome";v="157", "Chromium";v="157"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
        "accept-language": "zh-CN,zh;q=0.9",
    }

    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    cmp_end = start - timedelta(days=1)
    cmp_start = cmp_end - timedelta(days=6)

    # 多组日期格式，找 content-length≈423 且业务成功的 body
    day_sets = [
        (
            start.isoformat(),
            end.isoformat(),
            cmp_start.isoformat(),
            cmp_end.isoformat(),
        ),
        (
            start.strftime("%Y%m%d"),
            end.strftime("%Y%m%d"),
            cmp_start.strftime("%Y%m%d"),
            cmp_end.strftime("%Y%m%d"),
        ),
        # 浏览器抓包日期是 11-20，常见近 7 天窗口也可能固定到当天
        ("2026-11-13", "2026-11-19", "2026-11-06", "2026-11-12"),
        ("20261113", "20261119", "20261106", "20261112"),
    ]

    candidates = []
    for cs, ce, ps, pe in day_sets:
        param = {
            "currentStartDay": v(cs),
            "currentEndDay": v(ce),
            "compareStartDay": v(ps),
            "compareEndDay": v(pe),
            "collaborateType": v("ALL"),
        }
        req = {
            "serviceCode": "getSytSlrColltypePhotoListServiceV2",
            "param": param,
        }
        wraps = [
            req,
            {
                "reqParam": req,
                "subTenant": 1,
                "headers": "{}",
                "domainName": "",
            },
            {
                "reqParam": req,
                "subTenant": 1,
                "environment": None,
                "lane": None,
                "cookie": None,
                "headers": "{}",
                "domainName": "",
            },
            # JSON 省略 null 的手工版
            {"reqParam": req, "subTenant": 1},
            {
                "reqParam": req,
                "subTenant": 1,
                "environment": "",
                "lane": "",
                "cookie": "",
                "headers": "{}",
                "domainName": "",
            },
        ]
        for body in wraps:
            raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            candidates.append((len(raw.encode("utf-8")), body, raw))

    # 按与 423 的距离排序
    candidates.sort(key=lambda x: abs(x[0] - TARGET_LEN))
    print("closest body lengths:")
    for length, body, raw in candidates[:12]:
        print(length, raw[:180])

    attempts = []
    success = None
    # 先打最接近 423 的若干组
    for length, body, raw in candidates[:20]:
        headers["trace-id"] = f"1.0.0.{int(time.time() * 1000)}.13"
        resp = s.post(URL, headers=headers, data=raw.encode("utf-8"), timeout=30)
        data = resp.json()
        entry = {
            "len": length,
            "result": data.get("result"),
            "code": data.get("code"),
            "msg": data.get("msg") or data.get("errorMsg") or data.get("error_msg"),
            "data_preview": json.dumps(data.get("data"), ensure_ascii=False)[:300],
            "preview": json.dumps(data, ensure_ascii=False)[:500],
            "body": body,
        }
        attempts.append(entry)
        print(
            f"len={length} result={entry['result']} code={entry.get('code')} "
            f"msg={entry['msg']!r} data={entry['data_preview'][:60]}"
        )
        if data.get("result") == 1 and data.get("data") not in (None, {}, []):
            success = data
            break

    OUT.write_text(
        json.dumps(
            {
                "target_content_length": TARGET_LEN,
                "success": success,
                "closest_lens": [c[0] for c in candidates[:15]],
                "attempts": attempts,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("wrote", OUT)


if __name__ == "__main__":
    main()
