# -*- coding: utf-8 -*-
"""影刀可复制：调用本仓 ``publish_product`` 完整上架。

用法
----
1. 改下方配置区：``REPO_ROOT`` / ``ASSET_DIR`` / ``PRODUCT`` / ``COOKIE`` /
   ``MS_TOKEN`` / ``A_BOGUS``。
2. 浏览器已登录抖店；签名临近调用再填（会过期）。
3. **推荐**：在影刀里给 ``publish_product(..., execute_js=...)``，
   让 getSchema/提交走页内现签（见 ``doudian.publish.sign``）。
   本脚本默认直连（需当次 a_bogus 仍有效）。

素材子目录约定见 ``applications.doudian_publish.src.feishu_product.DEFAULT_FOLDERS``。
"""

from __future__ import annotations

# json：打印报告。
import json

# sys：仓库 path。
import sys

# Path：素材路径。
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# 一、配置区
# ---------------------------------------------------------------------------

REPO_ROOT = Path(r"d:\spider\p1")
ASSET_DIR = Path(r"【改成素材文件夹绝对路径】")
REPORT_DIR = ASSET_DIR.parent if str(ASSET_DIR) != "【改成素材文件夹绝对路径】" else Path(".")
DO_SUBMIT = True

COOKIE = r"【影刀填 Cookie 或 cookies JSON 路径】"
MS_TOKEN = r"【影刀填 msToken】"
A_BOGUS = r"【影刀填 a_bogus】"
CSRF_TOKEN = r""
FX_TOKEN = r""

# 精简 PRODUCT；也可换成飞书「当前商品」整份字典
PRODUCT: dict[str, Any] = {
    "title": "【商品完整标题】",
    "short_name": "",
    "category": ["母婴用品", "孕产妇用品", "待产用品"],
    "freight_id": 471868194,  # 优先写死，避免 previewDetail 风控
    "delivery_delay_day": "1",
    "category_properties": {},
    "skus": [
        {"name": "默认规格", "price": 19.9, "stock": 100, "code": "", "spec_pic": ""},
    ],
    "folders": {
        "pc": "电脑端主图-其他素材",
        "phone": "手机端主图-其他素材",
        "white": "白底图",
        "detail": "详情页切片-其他素材",
        "spec": "规格图",
    },
    "limits": {"pc": 5, "phone": 5, "white": 1, "detail": 40},
    "spec_name": "规格",
}

# ---------------------------------------------------------------------------
# 二、调用本仓流水线
# ---------------------------------------------------------------------------

sys.path.insert(0, str(REPO_ROOT))

from applications.doudian_publish.src.pipeline import publish_product  # noqa: E402


def _clean(s: str) -> str:
    s = (s or "").strip()
    return "" if (not s or s.startswith("【")) else s


def publish(
    product: dict[str, Any] | None = None,
    asset_dir: Path | None = None,
    *,
    execute_js=None,
) -> dict[str, Any]:
    """执行上架；可选传入 ``execute_js`` 做页内现签。"""
    cookie = _clean(COOKIE)
    if not cookie:
        return {
            "ok": [],
            "warn": [],
            "block": ["未配置 COOKIE（头字符串或 cookies JSON 路径）"],
        }
    return publish_product(
        dict(product or PRODUCT),
        cookie=cookie,
        asset_dir=asset_dir or ASSET_DIR,
        ms_token=_clean(MS_TOKEN) or None,
        a_bogus=_clean(A_BOGUS) or None,
        csrf_token=_clean(CSRF_TOKEN) or None,
        fx_token=_clean(FX_TOKEN) or None,
        execute_js=execute_js,
        do_submit=DO_SUBMIT,
        report_dir=REPORT_DIR,
    )


def main() -> int:
    report = publish()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not report.get("block") else 2


if __name__ == "__main__":
    raise SystemExit(main())
