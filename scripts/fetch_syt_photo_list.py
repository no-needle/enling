"""兼容入口：转调 `python -m kwaixiaodian photo-list`。

用法（仓库根目录）::

    python scripts/fetch_syt_photo_list.py
    python scripts/fetch_syt_photo_list.py --page-size 20 --out kwaixiaodian/.photo_list_out.json
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kwaixiaodian.cli import main  # noqa: E402


if __name__ == "__main__":
    # 默认写出完整响应当年落盘习惯；无参数时等价 photo-list --out ...
    argv = list(sys.argv[1:])
    if not argv:
        argv = ["photo-list", "--out", str(ROOT / "kwaixiaodian" / ".photo_list_out.json")]
    elif argv[0] != "photo-list":
        argv = ["photo-list", *argv]
    raise SystemExit(main(argv))
