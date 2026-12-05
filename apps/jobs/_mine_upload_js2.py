# -*- coding: utf-8 -*-
"""临时：深入 1655/7086.js，还原 local 上传请求拼装。"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "logs" / "tmall_upload_js_detail.json"


def grab(url: str) -> str:
    return urllib.request.urlopen(url, timeout=30).read().decode("utf-8", "ignore")


def around(text: str, needle: str, before: int = 300, after: int = 500, n: int = 5) -> list[str]:
    rows = []
    start = 0
    while len(rows) < n:
        i = text.find(needle, start)
        if i < 0:
            break
        rows.append(re.sub(r"\s+", " ", text[max(0, i - before) : i + after])[:700])
        start = i + len(needle)
    return rows


def main() -> int:
    u1655 = grab("https://g.alicdn.com/sell/tmall/0.8.67/1655.js")
    u7086 = grab("https://g.alicdn.com/sell/tmall/0.8.67/7086.js")
    u8074 = grab("https://g.alicdn.com/sell/tmall/0.8.67/8074.js")

    out = {
        "1655_append_file": around(u1655, '.append("file"', 400, 600),
        "1655_picUploadApi": around(u1655, "picUploadApi", 200, 400, 8),
        "1655_localUpload": around(u1655, "localUpload", 200, 400, 8),
        "7086_append_filename": around(u7086, ".append(e.filename", 400, 600),
        "7086_multipart": around(u7086, "multipart", 200, 400, 6),
        "7086_uploadUrl": around(u7086, "uploadUrl", 200, 400, 8),
        "8074_localUploadRef": around(u8074, "localUploadRef", 300, 500, 6),
        "8074_picUploadApi": around(u8074, "picUploadApi", 300, 500, 6),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, v in out.items():
        print("====", k, "count", len(v))
        for i, row in enumerate(v[:2]):
            print(f"[{i}]", row[:450])
            print()
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
