"""拼多多利润采集本地 CLI。

只用于当前工作区开发验证；TaskHub 调度统一走根 ``apps.pdd_crawler``。
"""

# argparse：标准库命令行解析。
import argparse
# json：标准库 JSON 输出。
import json
# pathlib：标准库路径处理。
from pathlib import Path
# sys：标准库模块搜索路径；从 crawler 目录直接运行时需要补上仓库根以导入 pdd 包。
import sys

# 本地 CLI 允许在 pdd/crawler 目录执行；补上 crawler 根（profit_crawler）和仓库根（pdd、common）。
_CRAWLER_ROOT = Path(__file__).resolve().parents[1]
_REPO_ROOT = _CRAWLER_ROOT.parents[1]
for _path in (str(_CRAWLER_ROOT), str(_REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from profit_crawler.job import run_collection_job


def main() -> int:
    parser = argparse.ArgumentParser(description="拼多多利润数据采集（dry-run 只校验配置；不加 --dry-run 会真实采集并写统一采集库）")
    parser.add_argument("job_file", type=Path, help="JSON 任务文件")
    parser.add_argument("--dry-run", action="store_true", help="只校验配置，不访问网络/写库")
    args = parser.parse_args()
    payload = json.loads(args.job_file.read_text(encoding="utf-8"))
    if args.dry_run:
        payload["dry_run"] = True
    result = run_collection_job(payload)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
