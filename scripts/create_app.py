"""兼容原创建命令，模板由恩零开发工具统一维护。"""

if __name__ == "__main__" and not __package__:
    import sys  # 直接执行脚本时，解释器只把 scripts 目录加入搜索路径。
    from pathlib import Path  # 按当前文件定位主仓库，避免依赖调用者的工作目录。
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from enling_adk.scaffold import _create
from enling_adk.__main__ import _main

if __name__ == "__main__":
    import sys  # 将旧命令的参数原样转给开发工具。
    raise SystemExit(_main(["create", *sys.argv[1:]]))
