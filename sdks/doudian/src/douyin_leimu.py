"""旧类目命令和导入入口。复用抖店类目实现，避免维护两份采集与同步逻辑。"""

import sys  # 将旧参数原样传给抖店子命令，并复用已加载的模块。
from pathlib import Path  # 限定兼容入口的查找范围，不修改全局搜索路径。

if __name__ == "__main__":
    from doudian.cli import main
    raise SystemExit(main(["leimu", *sys.argv[1:]]))

from doudian import leimu as _leimu
from doudian.leimu import *
from doudian.leimu import __all__

__path__ = [str(Path(__file__).resolve().parent / "_leimu_compat"), *_leimu.__path__]
__package__ = __name__
__spec__.submodule_search_locations = __path__
# 旧路径与新路径共享类定义，捕获异常时不因模块重复加载而漏掉错误。
for _name in ("category", "schema"):
    sys.modules[f"{__name__}.{_name}"] = getattr(_leimu, _name)
