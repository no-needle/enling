# -*- coding: utf-8 -*-
"""临时：生成合法尺寸 PNG，探 stream-upload 成功响应结构。"""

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

OUT = ROOT / "logs" / "tmall_stream_upload_ok.json"
PNG_PATH = ROOT / "logs" / "tmall_probe_200.png"


def make_png(w: int = 200, h: int = 200) -> bytes:
    """标准库手写 RGBA PNG，避免依赖 Pillow。"""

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
    PNG_PATH.write_bytes(png)
    print("png", len(png), "sig", list(png[:8]))

    result: dict = {}
    with launch_tmall_page(keep_open=True) as page:
        page.goto(
            "https://sell.publish.tmall.com/tmall/publish.htm"
            "?catId=121414004&fromAICategory=true&fromAIPublish=true&newRouter=1",
            wait_until="load",
            timeout=60_000,
        )
        page.wait_for_timeout(1000)
        su = (
            "https://stream-upload.taobao.com/api/upload.api"
            "?_input_charset=utf-8&appkey=tu&autoCompress=false&compress=false"
            "&folderId=0&picCompress=true&watermark=false"
        )
        resp = page.context.request.post(
            su,
            multipart={
                "file": {
                    "name": "probe200.png",
                    "mimeType": "image/png",
                    "buffer": png,
                }
            },
            headers={"referer": page.url},
        )
        text = resp.text()
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001
            body = None
        result["stream"] = {
            "status": resp.status,
            "keys": sorted(body.keys()) if isinstance(body, dict) else [],
            "body": body if isinstance(body, dict) else None,
            "preview": text[:1000],
        }
        print("stream", resp.status, result["stream"]["keys"], text[:300])

        # 再试 /tmall/uploadImage，带 token + 同 PNG
        token = page.evaluate(
            """() => {
              const m = document.cookie.match(/(?:^|; )_tb_token_=([^;]+)/);
              return m ? decodeURIComponent(m[1]) : '';
            }"""
        )
        for field in ("file", "imgFile", "image", "picFile"):
            r2 = page.context.request.post(
                f"https://sell.publish.tmall.com/tmall/uploadImage?_tb_token_={token}",
                multipart={
                    field: {
                        "name": "probe200.png",
                        "mimeType": "image/png",
                        "buffer": png,
                    },
                    "_tb_token_": token,
                    "type": "picture",
                    "picType": "image",
                },
                headers={
                    "x-requested-with": "XMLHttpRequest",
                    "referer": page.url,
                },
            )
            t2 = r2.text()
            print("uploadImage", field, r2.status, t2[:180])
            result.setdefault("uploadImage", []).append(
                {"field": field, "status": r2.status, "preview": t2[:400]}
            )
            if "不能为空" not in t2:
                break

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
