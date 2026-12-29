"""保留旧版 Python 调用方使用的 main 和类目输入解析入口。"""

import sys  # 未传 argv 时沿用命令行参数。
from doudian.cli import main as _main
from doudian.leimu.cli import _add_input_file


def main(argv=None):
    return _main(["leimu", *(sys.argv[1:] if argv is None else argv)])
