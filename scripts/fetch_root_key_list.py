"""单类目：词根需求归类最简测试。

仓库根目录执行（先 login 或已有 Session）::

    python scripts/fetch_root_key_list.py

默认用 TX「安睡裤/安心裤」（同账号曾跑通）。若要测 DY(新)，改下方常量；
DY 若返回 1000102/100013，一般是账号对该渠道/类目无数据权限，不是脚本拼参错误。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from common.envload import load_envs
from bianjie.client import DEFAULT_SESSION_PATH, BianjieClient
from bianjie.demand import DemandApiError

# ----- 改这里切换单条测试类目 -----
# TX 安睡裤/安心裤（洗护清洁剂… > 卫生巾/经期用品 > 安睡裤/安心裤）— 实测可通
PLATFORM = "TX"
CATE_ID = "127692025"
FIRST_CATE_ID = "50025705"
DATE = "202410"
DATES_TYPE = "month"

# DY(新) 个人护理 > 私处洗护 > 安睡裤/安心裤 — 若账号无权限会 1000102/100013
# PLATFORM = "DY"
# CATE_ID = "1000003548"
# FIRST_CATE_ID = "1000003462"
# DATE = (datetime.now().date() - timedelta(days=13)).strftime("%Y%m%d")
# DATES_TYPE = "week"


def main() -> int:
    load_envs("bianjie")

    client = BianjieClient()
    client.load_session(DEFAULT_SESSION_PATH)

    print(
        f"platform={PLATFORM} cate_id={CATE_ID} first_cate_id={FIRST_CATE_ID} "
        f"date={DATE} dates_type={DATES_TYPE}",
        flush=True,
    )
    try:
        data = client.root_key_list_auto(
            platform=PLATFORM,
            cate_id=CATE_ID,
            date=DATE,
            dates_type=DATES_TYPE,
            use_gpt=0,
            first_cate_id=FIRST_CATE_ID,
        )
    except DemandApiError as exc:
        print(f"failed code={exc.code} content={exc.content}", file=sys.stderr)
        if exc.code in (1000102, 100013):
            print(
                "提示：多为账号对 DY/该类目无词根数据权限或类目未授权，"
                "改常量换 TX 或已授权类目；无法靠改请求头绕过。",
                file=sys.stderr,
            )
        return 1

    out = _ROOT / "root_key_list_out.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=2)[:2000], flush=True)
    print(f"\n[saved] {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
