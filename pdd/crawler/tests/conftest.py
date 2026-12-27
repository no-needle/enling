"""测试路径引导：让 crawler 包和仓库公共包在任意工作目录可导入。"""

# sys：标准库，修改模块搜索路径。
import sys
# pathlib：标准库，按当前测试文件计算项目根目录。
from pathlib import Path

CRAWLER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = CRAWLER_ROOT.parents[1]
for path in (str(CRAWLER_ROOT), str(REPO_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)
