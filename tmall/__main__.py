# -*- coding: utf-8 -*-
"""支持 ``python -m tmall`` 启动。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
