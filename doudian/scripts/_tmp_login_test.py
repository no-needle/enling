# -*- coding: utf-8 -*-
"""临时登录联调（推荐改用正式 CLI）。

正式入口::

    python -m doudian login --shop 哇爱昶安母婴专卖店
"""

from __future__ import annotations

import sys

from common.envload import load_envs


def main() -> int:
    load_envs("doudian")
    from doudian.cli import main as cli_main

    argv = ["login", "--shop", "哇爱昶安母婴专卖店"]
    if len(sys.argv) > 1:
        # 允许透传额外参数：python .../_tmp_login_test.py --sms-provider fnyunhao
        argv.extend(sys.argv[1:])
    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
