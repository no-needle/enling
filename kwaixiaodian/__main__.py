"""支持 `python -m kwaixiaodian` 启动。

与 bianjie / doudian 相同：入口薄，逻辑集中在 cli。
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
