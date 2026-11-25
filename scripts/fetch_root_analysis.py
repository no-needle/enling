"""单类目：词根分析最简测试（归类取词根 → 按词根拉关键词）。

对应页面「词根分析」里按词根查关键词的一跳（DY: getDyKeyWordByRoot）。
不含商品表、不写飞书。

仓库根目录（需有效 Session，推荐 import-cookie，勿 login）::

    python scripts/fetch_root_analysis.py

默认对齐网页曾跑通的 DY 类目；改下方常量即可换类目/日期。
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
from bianjie.verify import normalize_root_list, root_word_of

# ----- 改这里：默认 = 网页抓包曾成功的「母婴用品 → 沐浴棉」-----
PLATFORM = "DY"
CATE_ID = "1000005882"
FIRST_CATE_ID = "1000005784"
DATE = "20261011"
DATES_TYPE = "week"
MAX_ROOTS = 5  # 只对前 N 个词根打关键词，避免一次请求过大

# 丝巾/披肩/头巾（服装）示例：
# CATE_ID = "1000009612"
# FIRST_CATE_ID = "1000003282"
# DATE = "20261106"


def main() -> int:
    load_envs("bianjie")
    client = BianjieClient()
    client.load_session(DEFAULT_SESSION_PATH)

    print(
        f"[1/2] root-list platform={PLATFORM} cate_id={CATE_ID} "
        f"first_cate_id={FIRST_CATE_ID} date={DATE} dates_type={DATES_TYPE}",
        flush=True,
    )
    try:
        root_payload = client.root_key_list_auto(
            platform=PLATFORM,
            cate_id=CATE_ID,
            date=DATE,
            dates_type=DATES_TYPE,
            use_gpt=0,
            first_cate_id=FIRST_CATE_ID,
        )
    except DemandApiError as exc:
        print(f"root-list failed code={exc.code} content={exc.content}", file=sys.stderr)
        return 1

    roots = normalize_root_list(root_payload)
    words = [w for w in (root_word_of(r) for r in roots) if w][:MAX_ROOTS]
    print(f"roots_all={len(roots)} use_words={words}", flush=True)
    if not words:
        print("无词根，跳过关键词", file=sys.stderr)
        return 1

    print(f"[2/2] keywords for {len(words)} roots", flush=True)
    try:
        if str(PLATFORM).upper() == "DY":
            kw_payload = client.get_dy_keyword_by_root(
                platform=PLATFORM,
                cate_id=CATE_ID,
                date=DATE,
                dates_type=DATES_TYPE,
                root_word_list=words,
                use_ai=False,
            )
        else:
            kw_payload = client.get_keyword_by_root(
                platform=PLATFORM,
                cate_id=CATE_ID,
                date=DATE,
                dates_type=DATES_TYPE,
                root_word_list=words,
                use_ai=False,
            )
    except DemandApiError as exc:
        print(f"keywords failed code={exc.code} content={exc.content}", file=sys.stderr)
        return 1

    result = {
        "request": {
            "platform": PLATFORM,
            "cate_id": CATE_ID,
            "first_cate_id": FIRST_CATE_ID,
            "date": DATE,
            "dates_type": DATES_TYPE,
            "root_words": words,
        },
        "roots_count": len(roots),
        "keywords": kw_payload,
    }
    out = _ROOT / "root_analysis_out.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    preview = json.dumps(kw_payload, ensure_ascii=False, indent=2)
    print(preview[:2000], flush=True)
    print(f"\n[saved] {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
