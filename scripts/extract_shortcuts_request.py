"""从 collaboration 包提取 SHORTCUTS / dataSet.run 实际发请求逻辑。"""

from __future__ import annotations

from pathlib import Path

FILES = [
    Path(r"d:\spider\p1\.tmp\syt_collab\abf72fbf.5d59f18c.js"),
    Path(r"d:\spider\p1\.tmp\syt_collab\index.190493a0.js"),
    Path(r"d:\spider\p1\.tmp\syt_collab\vendor.ce0c0b24.js"),
    Path(r"d:\spider\p1\.tmp\syt_js\chunk-utils.d353ee49.js"),
]

NEEDLES = [
    "serviceCode",
    "apiClassify",
    "SHORTCUTS",
    "subTenant",
    "gateway/photo/list",
    "please check",
    "请检查下网络",
    "kpro",
    "/rest/business/gateway",
]


def dump(path: Path, needle: str, radius: int = 280, limit: int = 2) -> None:
    text = path.read_text(encoding="utf-8", errors="ignore")
    if needle not in text:
        return
    print(f"##### {path.name} :: {needle} #####")
    idx = 0
    n = 0
    while n < limit:
        pos = text.find(needle, idx)
        if pos < 0:
            break
        n += 1
        print(text[max(0, pos - radius) : pos + radius].replace("\n", " ")[:700])
        print("---")
        idx = pos + len(needle)


def main() -> None:
    for path in FILES:
        if not path.exists():
            continue
        for needle in NEEDLES:
            dump(path, needle)


if __name__ == "__main__":
    main()
