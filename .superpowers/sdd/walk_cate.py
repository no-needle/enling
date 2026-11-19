"""临时：从一级类目向下查找「安睡裤」「安心裤」。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bianjie.client import BianjieClient
from bianjie.demand import DEFAULT_PLUGS_BASE

TARGETS = ("安睡裤", "安心裤")


def fetch_children(client: BianjieClient, cate_id: str, platform: str = "DY"):
    """尝试几种常见参数形态。"""
    variants = [
        {"id": cate_id, "platform": platform},
        {"cateId": cate_id, "platform": platform},
        {"pid": cate_id, "platform": platform},
        {"categoryId": cate_id, "platform": platform},
    ]
    for params in variants:
        resp = client.get(
            "/category/getCategoryById",
            params=params,
            base_url=DEFAULT_PLUGS_BASE,
        )
        body = resp.json()
        data = body.get("data")
        if body.get("code") == 0 and data:
            return params, data
    # 也试 ByPid 风格 DY trend
    for path in (
        "/category/getDyGoodsTrendCateListByPid",
        "/category/getSoaringGoodsCateListByPid",
    ):
        resp = client.get(
            path,
            params={"pid": cate_id, "platform": platform},
            base_url=DEFAULT_PLUGS_BASE,
        )
        body = resp.json()
        if body.get("code") == 0 and body.get("data"):
            return {"path": path, "pid": cate_id}, body["data"]
    return None, None


def walk(client: BianjieClient, node: dict, path_names: list[str], path_ids: list[str], hits: list):
    name = str(node.get("name") or "")
    nid = str(node.get("id") or "")
    cur_names = path_names + [name]
    cur_ids = path_ids + [nid]
    joined = "/".join(cur_names)
    if any(t in name or t in joined for t in TARGETS):
        hits.append(
            {
                "names": cur_names,
                "ids": cur_ids,
                "isLeaf": node.get("isLeaf"),
                "node": {"id": nid, "name": name, "isLeaf": node.get("isLeaf")},
            }
        )
        print("HIT", joined, cur_ids)

    if node.get("isLeaf") == "Y":
        return

    # 限制深度，避免过宽
    if len(cur_ids) > 5:
        return

    time.sleep(0.35)
    how, children = fetch_children(client, nid)
    if not children:
        return
    if isinstance(children, dict):
        # 可能包了一层
        children = children.get("list") or children.get("data") or children.get("children") or [children]
    if not isinstance(children, list):
        return
    print(f"  children of {joined} ({nid}) via {how}: {len(children)}")
    for ch in children:
        if not isinstance(ch, dict):
            continue
        walk(client, ch, cur_names, cur_ids, hits)


def main() -> int:
    client = BianjieClient()
    client.load_session(ROOT / ".bianjie_session.json")

    # 先确认 getCategoryById 参数
    how, sample = fetch_children(client, "20055")
    print("sample 20055 via", how)
    print(json.dumps(sample, ensure_ascii=False, indent=2)[:1500])

    resp = client.get(
        "/category/categoryFirstList",
        params={"platform": "DY"},
        base_url=DEFAULT_PLUGS_BASE,
    )
    roots = resp.json().get("data") or []
    # 优先可疑父级
    prefer = {"20055", "20067", "20073", "20068"}
    ordered = [r for r in roots if str(r.get("id")) in prefer] + [
        r for r in roots if str(r.get("id")) not in prefer
    ]

    hits: list = []
    for root in ordered:
        print("ROOT", root.get("id"), root.get("name"))
        walk(client, root, [], [], hits)
        if hits:
            break

    out = ROOT / ".superpowers" / "sdd" / "cate_hits.json"
    out.write_text(json.dumps(hits, ensure_ascii=False, indent=2), encoding="utf-8")
    print("hits=", len(hits), "->", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
