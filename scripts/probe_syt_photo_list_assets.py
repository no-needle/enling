"""带 Cookie 打开协作详情页，抓脚本 URL，并在资源里搜 photo/list。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
OUT = ROOT / "kwaixiaodian" / ".photo_list_asset_hits.json"
PAGE = "https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail"


def load_session() -> requests.Session:
    payload = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    sess = requests.Session()
    for item in payload.get("cookies") or []:
        sess.cookies.set(
            item["name"],
            item["value"],
            domain=item.get("domain") or ".kwaixiaodian.com",
            path=item.get("path") or "/",
        )
    return sess


def main() -> int:
    sess = load_session()
    headers = {
        "Accept": "text/html,application/xhtml+xml",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
        ),
        "Referer": "https://syt.kwaixiaodian.com/",
    }
    resp = sess.get(PAGE, headers=headers, timeout=30, allow_redirects=True)
    print(f"final_url={resp.url}")
    print(f"status={resp.status_code} len={len(resp.text)}")
    print(f"cookie_names={sorted({c.name for c in sess.cookies})}")

    script_srcs = re.findall(r'src=["\']([^"\']+)["\']', resp.text)
    print(f"script_tags={len(script_srcs)}")
    for src in script_srcs[:50]:
        print(f"  {src}")

    # 也从 webpack 预加载 / link 里挖
    link_hrefs = re.findall(r'href=["\']([^"\']+\.js[^"\']*)["\']', resp.text)
    candidates = []
    for u in script_srcs + link_hrefs:
        if u.startswith("//"):
            u = "https:" + u
        elif u.startswith("/"):
            u = "https://syt.kwaixiaodian.com" + u
        if u.startswith("http") and ".js" in u:
            candidates.append(u)
    candidates = sorted(set(candidates))
    print(f"js_candidates={len(candidates)}")

    hits = []
    for url in candidates:
        try:
            js = sess.get(url, headers=headers, timeout=30)
            text = js.text
        except requests.RequestException as exc:
            print(f"fail {url}: {exc}")
            continue
        if "photo/list" in text or "gateway/photo" in text:
            print(f"HIT {url}")
            for m in re.finditer(r".{0,120}photo/list.{0,200}", text):
                hits.append({"url": url, "snippet": m.group(0)})
                print(m.group(0)[:280])
                break
        # 宽松一点：photoList
        elif "photoList" in text or "PhotoList" in text:
            print(f"soft-hit photoList {url}")
            hits.append({"url": url, "kind": "photoList"})

    # 若页面被踢到登录，直接搜常见 CDN 生意通包名不现实；额外试 gateway 目录其它接口看鉴权差异
    api_headers = {
        "Accept": "application/json",
        "Content-Type": "application/json;charset=UTF-8",
        "Origin": "https://syt.kwaixiaodian.com",
        "Referer": PAGE,
        "kpn": "KWAIXIAODIAN",
        "kpf": "PC_WEB",
    }
    for path in [
        "/rest/business/gateway/common/conf",
        "/rest/business/gateway/photo/list",
        "/rest/business/gateway/common/listBigPromotion",
    ]:
        r = sess.post(
            "https://syt.kwaixiaodian.com" + path,
            headers=api_headers,
            json={},
            timeout=30,
        )
        print(f"api {path} -> {r.status_code} {r.text[:180]}")

    OUT.write_text(json.dumps({"hits": hits, "scripts": candidates}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
