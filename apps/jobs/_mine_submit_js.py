# -*- coding: utf-8 -*-
"""临时：从 publish 页脚本 URL 与本地 HTML 中定位 submit.htm 拼包逻辑。"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "logs" / "tmall_submit_js_mine.json"
HTML = ROOT / "logs" / "tmall_publish.htm"


def grab(url: str) -> str:
    return urllib.request.urlopen(url, timeout=30).read().decode("utf-8", "ignore")


def around(text: str, needle: str, before: int = 250, after: int = 450, n: int = 6) -> list[str]:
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
    html = HTML.read_text(encoding="utf-8", errors="ignore")
    script_urls = sorted(
        set(
            re.findall(
                r"https://g\.alicdn\.com/sell/tmall/[^\"'\s]+\.js",
                html,
            )
        )
    )
    # 也抓 ?? 合并包拆开的主 chunk 列表
    chunk_urls = sorted(
        set(
            re.findall(
                r"https://g\.alicdn\.com/sell/tmall/[0-9.]+/[0-9]+\.js",
                html,
            )
        )
    )
    print("script_urls", len(script_urls), "chunks", len(chunk_urls))

    needles = (
        "submit.htm",
        "submitType=draft",
        "draftSubmit",
        "jsonBody",
        "formValues",
        "catId",
        "globalExtendInfo",
    )
    report: dict = {"script_urls": script_urls[:40], "hits": []}

    # 先在 HTML 内嵌 Json 的 request 区附近不够，下 chunk 搜 submit.htm
    targets = chunk_urls[:40] or script_urls[:20]
    for url in targets:
        try:
            text = grab(url)
        except Exception as exc:  # noqa: BLE001
            report["hits"].append({"url": url, "error": str(exc)})
            continue
        counts = {n: text.count(n) for n in needles}
        if not any(counts.values()):
            continue
        entry = {
            "url": url,
            "counts": counts,
            "ctx_submit_htm": around(text, "submit.htm"),
            "ctx_draft": around(text, "submitType=draft"),
            "ctx_jsonBody": around(text, "jsonBody", n=4),
            "ctx_formValues": around(text, "formValues", n=3),
        }
        report["hits"].append(entry)
        print(
            url.split("/")[-1],
            {k: v for k, v in counts.items() if v},
        )

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("hits", len(report["hits"]), "wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
