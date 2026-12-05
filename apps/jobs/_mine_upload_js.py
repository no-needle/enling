# -*- coding: utf-8 -*-
"""临时：下载 sell/tmall 包 JS，定位 /tmall/uploadImage 的 FormData 字段。"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "logs" / "tmall_upload_js_mine.json"
URLS = [
    "https://g.alicdn.com/sell/tmall/0.8.67/8074.js",
    "https://g.alicdn.com/sell/tmall/0.8.67/7086.js",
    "https://g.alicdn.com/sell/tmall/0.8.67/5214.js",
    "https://g.alicdn.com/sell/tmall/0.8.67/1655.js",
]


def contexts(text: str, needle: str, n: int = 8) -> list[str]:
    rows = []
    for m in re.finditer(re.escape(needle), text):
        i = m.start()
        rows.append(re.sub(r"\s+", " ", text[max(0, i - 140) : i + 260])[:400])
        if len(rows) >= n:
            break
    return rows


def main() -> int:
    report = []
    for url in URLS:
        raw = urllib.request.urlopen(url, timeout=30).read().decode("utf-8", "ignore")
        entry = {
            "url": url,
            "len": len(raw),
            "counts": {
                k: raw.count(k)
                for k in (
                    "uploadImage",
                    "picUploadApi",
                    "FormData",
                    "localUpload",
                    "Filedata",
                    'append("file"',
                    "append('file'",
                    'append("image"',
                    "multipart",
                )
            },
            "ctx_uploadImage": contexts(raw, "uploadImage"),
            "ctx_FormData": contexts(raw, "FormData", 6),
            "ctx_localUpload": contexts(raw, "localUpload", 6),
        }
        # 抓 append( 附近
        appends = []
        for m in re.finditer(r"\.append\(([^)]{0,80})\)", raw):
            s = m.group(0)
            if any(x in s.lower() for x in ("file", "image", "pic", "token", "type")):
                appends.append(s)
                if len(appends) >= 20:
                    break
        entry["append_calls"] = appends
        report.append(entry)
        print(url.split("/")[-1], entry["counts"], "appends", appends[:8])

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
