# -*- coding: utf-8 -*-
"""支持 ``python -m pdd`` 的入口。

与其他业务包（bianjie / doudian / kwaixiaodian / tmall）一致：入口只转 cli.main。
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
