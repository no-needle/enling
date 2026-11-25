"""提取 timeData.formateParams / photoList.params 真实字段形态。"""

from __future__ import annotations

import re
from pathlib import Path

JS = Path(r"d:\spider\p1\.tmp\syt_collab\index.190493a0.js")
OUT = Path(r"d:\spider\p1\.tmp\syt_collab\formate_params.txt")


def main() -> None:
    text = JS.read_text(encoding="utf-8", errors="ignore")
    soft = text
    for _ in range(3):
        soft = soft.replace("\\n", "\n").replace('\\"', '"')

    needles = [
        "formateParams",
        "currentStartDay",
        "currentEndDay",
        "photoList.params",
        "cooperationVideoType",
        "ratioType",
        "timeRange",
        "SEVEN_DAY",
        "offsetMap",
        "getSytSlrColltypePhotoListServiceV2",
    ]
    chunks: list[str] = []
    for n in needles:
        idx = 0
        count = 0
        while count < 4:
            pos = soft.find(n, idx)
            if pos < 0:
                break
            count += 1
            chunk = soft[max(0, pos - 250) : pos + 500]
            chunks.append(f"===== {n} #{count} @{pos} =====\n{chunk}\n")
            idx = pos + len(n)

    for m in re.finditer(r"activeKey[^\n]{0,120}", soft):
        chunks.append("activeKey-line: " + m.group(0)[:160])
        if len([c for c in chunks if c.startswith("activeKey")]) > 30:
            break

    OUT.write_text("\n".join(chunks), encoding="utf-8")
    print(f"wrote {OUT} parts={len(chunks)}")


if __name__ == "__main__":
    main()
