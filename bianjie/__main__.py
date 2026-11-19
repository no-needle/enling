"""支持 `python -m bianjie` 启动。

Python 约定：当用 `python -m 包名` 运行时，会执行该包下的 `__main__.py`。
这里不写业务逻辑，只转调 `cli.main()`，保持“入口薄、逻辑集中在 cli”。

`raise SystemExit(main())`：把 main 的返回码变成进程退出码。
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
