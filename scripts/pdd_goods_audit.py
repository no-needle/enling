# -*- coding: utf-8 -*-
"""查一个拼多多商品的审核状态与驳回原因。

为什么要有这个脚本
------------------
``pdd_publish`` 只把提交结果写进报告（``submitted=True`` 就收工），而拼多多的
「提交成功」不等于「审核通过」：商品可能落到「已驳回」分类里，但接口当时
返回的是 ``success=true``。要定位驳回原因，得回读商品的审核字段：

    check_status    审核状态位
    reject_reason   驳回原因（数组，通常是字符串列表）
    reject_status   驳回状态
    check_comment   审核备注

拼多多没有单独的「查驳回原因」接口，这些字段挂在商品详情上，所以本脚本
挨个试已知的详情查询路径，把第一个能返回商品数据的响应的关键字段打出来。

用法::

    python scripts/pdd_goods_audit.py 1039381289804
    python scripts/pdd_goods_audit.py 1039381289804 --json

    # 一次查多个
    python scripts/pdd_goods_audit.py 1039381289804 1039379782166
"""

from __future__ import annotations

# argparse：命令行解析。支持一次给多个 goods_id。
import argparse

# json：把服务端原始响应打出来。有些类目返回结构不一样，原样看最可靠。
import json

# sys：设置 stdout 编码，避免 Windows 控制台打中文报错。
import sys

from taskhub_core.envload import load_envs

load_envs("pdd")

from pdd.client import PddApiError, PddClient  # noqa: E402
from pdd.login import ensure_login  # noqa: E402
from pdd.session.store import AccountStore, normalize_alias  # noqa: E402

# 已知的商品详情查询路径。按「最可能有效」排序，逐个试。
#
# 这些路径都来自仓库里早先的探测脚本（``pdd/probe_api*.py``），
# 不是猜的：
#   - ``query/commit/detail``      当前编辑单详情（回读草稿/待审商品）
#   - ``query/commit/on_shop/detail`` 在售商品详情
#   - ``query/commit/list``        商品列表（用来确认商品还在不在）
_DETAIL_PATHS = (
    ("/glide/v2/mms/query/commit/detail", {"goods_id": None}),
    ("/glide/v2/mms/query/commit/on_shop/detail", {"goods_id": None}),
)

# 关心这些字段：审核相关全在这里。
_AUDIT_KEYS = (
    "check_status",
    "reject_reason",
    "reject_status",
    "check_comment",
    "check_id",
    "check_name",
    "goods_status",
    "status",
    "is_onsale",
    "is_draft",
    "goods_name",
)


def _walk_result(result: object) -> dict:
    """从 ``result`` 里找出商品主结构（不同接口层级不一）。"""
    if not isinstance(result, dict):
        return {}
    # 常见包装：result 本身就是商品；或 result.goods / result.goods_info
    for key in ("goods", "goods_info", "commit", "commit_info", "detail"):
        inner = result.get(key)
        if isinstance(inner, dict):
            return inner
    return result


def query_one(client: PddClient, goods_id: int, *, show_raw: bool) -> dict:
    """挨个试详情路径，返回第一个带商品数据的响应。"""
    last_err = ""
    for path, template in _DETAIL_PATHS:
        body = {k: (goods_id if v is None else v) for k, v in template.items()}
        try:
            data = client.api_post(path, json_body=body)
        except PddApiError as exc:
            last_err = "%s: %s" % (path, exc)
            print("  [x] %-44s %s" % (path, str(exc)[:70]))
            continue

        result = (data or {}).get("result") if isinstance(data, dict) else None
        goods = _walk_result(result)
        if not goods:
            print("  [-] %-44s result 为空" % path)
            continue

        print("  [+] %-44s 命中" % path)
        if show_raw:
            print(json.dumps(result, ensure_ascii=False, indent=2)[:3000])
        return goods
    if last_err:
        print("  最后错误:", last_err[:200])
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="查拼多多商品审核/驳回原因")
    parser.add_argument("goods_ids", nargs="+", type=int, help="商品 id，可多个")
    parser.add_argument("--json", action="store_true", help="打印服务端原始 result")
    parser.add_argument(
        "--account",
        default="哇爱旗舰店",
        help="店铺别名（会归一成 pdd_<店铺名>.json），默认 哇爱旗舰店",
    )
    parser.add_argument("--no-login", action="store_true", help="跳过登录态刷新，直接用磁盘 Cookie")
    args = parser.parse_args(argv)

    alias = normalize_alias(args.account)
    session_path = AccountStore().path_for(alias)

    # 先试磁盘 Cookie。拼多多的 PASS_ID 存活时间不长（16:51 能发布，
    # 17:00 就报「会话已过期」），所以拿不到时再走 ensure_login 刷新。
    client = PddClient()
    if session_path.is_file():
        client.load_session(session_path)
        print("已加载会话:", session_path.name)
    else:
        print("会话文件不存在:", session_path)

    if not args.no_login:
        try:
            summary = ensure_login(session_path=session_path, cdp_url=None, phone=None)
            print("登录探针:", summary)
        except Exception as exc:  # noqa: BLE001 — 探针失败不阻断，先用现有 Cookie 试
            print("登录探针失败（继续用现有 Cookie 试）: %s" % (exc,))

    for goods_id in args.goods_ids:
        print()
        print("=" * 66)
        print("goods_id = %s" % goods_id)
        print("=" * 66)
        goods = query_one(client, goods_id, show_raw=args.json)
        if not goods:
            print("  没拿到商品数据，可能已被删除，或接口都需要额外参数")
            continue

        print("  ── 审核相关字段 ──")
        for key in _AUDIT_KEYS:
            if key in goods:
                value = goods[key]
                text = json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else str(value)
                print("    %-16s %s" % (key, text[:160]))

    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
