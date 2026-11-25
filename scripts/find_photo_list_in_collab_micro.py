"""下载 kwaishop-tianhe-collaboration-pc 微应用资源，定位 photo/list 参数。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".tmp" / "syt_collab"
CACHE.mkdir(parents=True, exist_ok=True)
SESSION_PATH = ROOT / "kwaixiaodian" / ".kwaixiaodian_session.json"
ENTRY = (
    "https://p5-ec.eckwai.com/kos/nlav12333/web-assets/"
    "kwaishop-tianhe-collaboration-pc/index.20260303.152341.txt"
)
OUT = ROOT / "kwaixiaodian" / ".photo_list_callsite.json"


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


def main() -> int:
    s = sess()
    entry_text = s.get(ENTRY, timeout=30).text
    (CACHE / "entry.txt").write_text(entry_text, encoding="utf-8")
    print(f"entry_len={len(entry_text)}")
    print(entry_text[:800])

    # entry 可能是 HTML / JS 清单
    urls = []
    for m in re.findall(r"https://[^\"'\\s]+", entry_text):
        urls.append(m.rstrip("',);"))
    for m in re.findall(r"[\"'](/?[^\"']+\.js[^\"']*)[\"']", entry_text):
        urls.append(urljoin(ENTRY, m))
    for m in re.findall(r"src=[\"']([^\"']+)[\"']", entry_text):
        urls.append(urljoin(ENTRY, m))

    # 同目录常见文件
    base = ENTRY.rsplit("/", 1)[0] + "/"
    urls.extend(
        [
            base + name
            for name in [
                "index.js",
                "main.js",
                "kmi.js",
                "remoteEntry.js",
            ]
        ]
    )
    urls = sorted(set(urls))
    print(f"candidate_urls={len(urls)}")
    for u in urls[:40]:
        print(u)

    hits = []
    downloaded = []
    for url in urls:
        if not url.startswith("http"):
            continue
        try:
            r = s.get(url, timeout=60)
            if r.status_code != 200 or len(r.content) < 50:
                print(f"skip {url} status={r.status_code}")
                continue
        except requests.RequestException as exc:
            print(f"fail {url}: {exc}")
            continue
        name = re.sub(r"[^a-zA-Z0-9._-]+", "_", url.split("?")[0].split("/")[-1])
        path = CACHE / name
        path.write_bytes(r.content)
        downloaded.append(str(path))
        text = r.text
        if any(x in text for x in ("photo/list", "gateway/photo", "photoList")):
            print(f"HIT {url}")
            for needle in ("photo/list", "gateway/photo", "photoList", "PhotoList"):
                start = 0
                n = 0
                while n < 5:
                    pos = text.find(needle, start)
                    if pos < 0:
                        break
                    n += 1
                    snippet = text[max(0, pos - 200) : pos + 350].replace("\n", " ")
                    hits.append({"url": url, "needle": needle, "pos": pos, "snippet": snippet})
                    print(f"  {needle}#{n}: {snippet[:320]}")
                    start = pos + len(needle)

    # 若 entry 是 HTML，再解析 script
    if "<script" in entry_text.lower() or "import(" in entry_text:
        more = re.findall(r"https://[^\"']+kwaishop-tianhe-collaboration-pc[^\"']+", entry_text)
        print(f"more from entry html/js: {len(more)}")
        for u in sorted(set(more)):
            print(u)

    # 暴力：列目录不可用时，用 entry 文本里所有 .js 相对路径再下
    rel_js = sorted(set(re.findall(r"[A-Za-z0-9._/-]+\.js", entry_text)))
    print(f"rel_js={rel_js[:50]}")
    for rel in rel_js:
        url = urljoin(base, rel)
        if url in urls:
            continue
        try:
            r = s.get(url, timeout=60)
            if r.status_code != 200:
                continue
            path = CACHE / re.sub(r"[^a-zA-Z0-9._-]+", "_", rel.replace("/", "_"))
            path.write_bytes(r.content)
            text = r.text
            if "photo/list" in text or "gateway/photo" in text:
                print(f"HIT-rel {url}")
                pos = text.find("photo/list")
                if pos < 0:
                    pos = text.find("gateway/photo")
                snippet = text[max(0, pos - 200) : pos + 350].replace("\n", " ")
                hits.append({"url": url, "snippet": snippet})
                print(snippet[:400])
        except requests.RequestException:
            pass

    OUT.write_text(
        json.dumps({"entry": ENTRY, "hits": hits, "downloaded": downloaded}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"wrote {OUT} hits={len(hits)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
