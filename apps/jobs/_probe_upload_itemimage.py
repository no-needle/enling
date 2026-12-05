# -*- coding: utf-8 -*-
"""临时：按前端默认 name=itemImage 探测 /tmall/uploadImage。"""

from __future__ import annotations

import json
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402
from tmall.browser.runtime import launch_tmall_page  # noqa: E402

OUT = ROOT / "logs" / "tmall_uploadImage_itemImage.json"


def make_png(w: int = 200, h: int = 200) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    rgba = bytes((200, 100, 50, 255))
    raw = b"".join(b"\x00" + rgba * w for _ in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def main() -> int:
    load_envs("tmall")
    png = make_png()
    rows: list[dict] = []
    with launch_tmall_page(keep_open=True) as page:
        page.goto(
            "https://sell.publish.tmall.com/tmall/publish.htm"
            "?catId=121414004&fromAICategory=true&fromAIPublish=true&newRouter=1",
            wait_until="load",
            timeout=60_000,
        )
        page.wait_for_timeout(800)
        token = page.evaluate(
            """() => {
              const m = document.cookie.match(/(?:^|; )_tb_token_=([^;]+)/);
              return m ? decodeURIComponent(m[1]) : '';
            }"""
        )
        for field in ("itemImage", "file"):
            for extras in (
                {},
                {"type": "picture", "picType": "image"},
            ):
                mp: dict = {
                    field: {
                        "name": "probe200.png",
                        "mimeType": "image/png",
                        "buffer": png,
                    },
                    "_tb_token_": token,
                }
                mp.update(extras)
                resp = page.context.request.post(
                    f"https://sell.publish.tmall.com/tmall/uploadImage?_tb_token_={token}",
                    multipart=mp,
                    headers={
                        "x-requested-with": "XMLHttpRequest",
                        "referer": page.url,
                        "accept": "application/json",
                    },
                )
                text = resp.text()
                print(field, list(extras.keys()), resp.status, text[:250])
                rows.append(
                    {
                        "field": field,
                        "extras": extras,
                        "status": resp.status,
                        "preview": text[:600],
                    }
                )
                if any(x in text for x in ('"success":1', '"code":"0"', "imgURL", "imgUrl")):
                    break
    OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
