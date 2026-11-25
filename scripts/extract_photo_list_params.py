"""从 collaboration index 包提取 photo/list 的 beforeRequest 与默认 param。"""

from __future__ import annotations

import json
import re
from pathlib import Path

JS = Path(r"d:\spider\p1\.tmp\syt_collab\index.190493a0.js")
OUT = Path(r"d:\spider\p1\kwaixiaodian\.photo_list_extracted.json")


def main() -> None:
    text = JS.read_text(encoding="utf-8", errors="ignore")

    # 找到 serviceCode 附近大段
    markers = [
        "getSytSlrColltypePhotoListServiceV2",
        "slimCollaborationDetail_photoList",
        "slimCollaborationDetail_videoList",
        "/rest/business/gateway/photo/list",
        "beforeRequestHandleInfo",
        "formateParams",
        "collaborateType",
    ]
    extracted: dict = {"markers": {}}
    for m in markers:
        pos = text.find(m)
        extracted["markers"][m] = pos
        if pos >= 0:
            print(f"--- {m} @{pos} ---")
            print(text[max(0, pos - 300) : pos + 800].replace("\\n", "\n")[:1200])
            print()

    # 尝试把转义 JSON 片段拉出来：含 photo/list 的 api 配置
    # 前端把 schema 嵌在字符串里，形如 {\"apiInfo\":{...path\":\"/rest/business/gateway/photo/list\"...
    pattern = re.compile(
        r'\{\\"apiInfo\\":\{\\"apiClassify\\":1,\\"path\\":\\"/rest/business/gateway/photo/list\\".{0,2500}?\\"apiCode\\":\\"slimCollaborationDetail_(?:photoList|videoList)\\"\}'
    )
    blocks = pattern.findall(text)
    print(f"regex blocks={len(blocks)}")
    decoded_blocks = []
    for i, block in enumerate(blocks):
        # 先反一层 JSON 字符串转义
        try:
            # block 本身是带 \" 的片段，包一层引号再 loads
            decoded = json.loads('"' + block.replace('"', '\\"') + '"')
        except Exception:
            # 手动替换
            decoded = (
                block.replace('\\"', '"')
                .replace("\\\\n", "\n")
                .replace("\\\\", "\\")
            )
        decoded_blocks.append(decoded)
        print(f"==== block {i} ====")
        print(str(decoded)[:1500])

    # 再找 fetchVideoList / photoList.params 默认值
    for needle in [
        "serviceCode: \\\"getSytSlrColltypePhotoListServiceV2\\\"",
        'serviceCode: \\"getSytSlrColltypePhotoListServiceV2\\"',
        "getSytSlrColltypePhotoListServiceV2",
    ]:
        pos = text.find(needle) if needle != "getSytSlrColltypePhotoListServiceV2" else text.find(needle)
        if pos < 0:
            continue
        chunk = text[pos : pos + 1500]
        print(f"==== service chunk ====")
        print(chunk.replace("\\n", "\n")[:1500])
        break

    OUT.write_text(
        json.dumps(
            {
                "decoded_blocks": decoded_blocks,
                "markers": extracted["markers"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
