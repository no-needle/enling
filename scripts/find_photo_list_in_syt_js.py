"""下载生意通主包与 HTML 内嵌配置，定位 photo/list 调用形态。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".tmp" / "syt_js"
CACHE.mkdir(parents=True, exist_ok=True)
SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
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


def download(s: requests.Session, url: str) -> Path:
    name = re.sub(r"[^a-zA-Z0-9._-]+", "_", url.split("/")[-1]) or "index.js"
    path = CACHE / name
    if not path.exists() or path.stat().st_size < 100:
        r = s.get(url, timeout=60)
        r.raise_for_status()
        path.write_bytes(r.content)
        print(f"downloaded {name} bytes={len(r.content)}")
    else:
        print(f"cached {name} bytes={path.stat().st_size}")
    return path


def dump_hits(text: str, label: str) -> None:
    needles = [
        "photo/list",
        "gateway/photo",
        "photoList",
        "PhotoList",
        "slimCollaboration",
        "collaboration",
    ]
    for needle in needles:
        if needle not in text:
            continue
        print(f"=== {label} contains {needle} ===")
        start = 0
        n = 0
        while n < 3:
            pos = text.find(needle, start)
            if pos < 0:
                break
            n += 1
            snippet = text[max(0, pos - 160) : pos + 220].replace("\n", " ")
            print(f"#{n} @{pos}: {snippet}")
            start = pos + len(needle)


def main() -> int:
    s = sess()
    html = s.get(PAGE, timeout=30).text
    (CACHE / "page.html").write_text(html, encoding="utf-8")

    # 内嵌 window 配置 / 微应用列表
    for pat in [
        r"window\.[A-Z0-9_]+ ?= ?\{.*?\};",
        r"microApps.?=.?\[.*?\]",
        r"collaboration[^\"']{0,80}",
        r"https://[^\"']+collaboration[^\"']+",
        r"https://[^\"']+syt[^\"']+\.js",
    ]:
        ms = re.findall(pat, html, flags=re.I | re.S)
        if ms:
            print(f"html-pattern {pat[:40]} -> {len(ms)}")
            for m in ms[:5]:
                print(m[:300])

    script_srcs = re.findall(r'src=["\']([^"\']+)["\']', html)
    paths = []
    for src in script_srcs:
        if src.startswith("//"):
            src = "https:" + src
        paths.append(src)
        dump_hits(download(s, src).read_text(encoding="utf-8", errors="ignore"), src.split("/")[-1])

    # 从主包里再挖懒加载 chunk 名
    kmi = next((p for p in paths if "/kmi." in p), None)
    if kmi:
        text = download(s, kmi).read_text(encoding="utf-8", errors="ignore")
        chunk_urls = sorted(
            set(
                re.findall(
                    r"https://[^\"']+kwaishop-syt[^\"']+\.js",
                    text,
                )
            )
        )
        lazy = sorted(
            set(
                re.findall(
                    r"[\"'](chunk-[a-zA-Z0-9._-]+\.js)[\"']",
                    text,
                )
            )
        )
        print(f"kmi remote js urls={len(chunk_urls)} lazy names={len(lazy)}")
        for u in chunk_urls[:30]:
            print(" remote", u)
        for name in lazy[:40]:
            print(" lazy", name)
            # 拼 CDN 前缀：与 kmi 同目录
            base = kmi.rsplit("/", 1)[0] + "/"
            url = base + name
            try:
                dump_hits(
                    download(s, url).read_text(encoding="utf-8", errors="ignore"),
                    name,
                )
            except Exception as exc:
                print(f"  skip {name}: {exc}")

    # 全 CACHE 再扫一遍 photo/list
    print("==== full cache scan ====")
    for f in CACHE.glob("*.js"):
        text = f.read_text(encoding="utf-8", errors="ignore")
        if "photo/list" in text or "gateway/photo" in text:
            dump_hits(text, f.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
