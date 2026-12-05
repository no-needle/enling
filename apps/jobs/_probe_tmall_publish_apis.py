# -*- coding: utf-8 -*-
"""临时：用当前 Session 探活天猫发布接口，并结合准备结果走类目级联。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tmall.client import (  # noqa: E402
    CATEGORY_CHILDREN_PATH,
    DEFAULT_API_BASE,
    SessionExpiredError,
    TmallClient,
)

PREPARE = ROOT / "logs" / "tmall_prepare_result.json"
OUT = ROOT / "logs" / "tmall_publish_probe.json"


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            str(i.get("text") if isinstance(i, dict) else i) for i in value
        )
    return str(value or "")


def category_url(cat_id: str | None = None) -> str:
    base = f"{DEFAULT_API_BASE.rstrip('/')}{CATEGORY_CHILDREN_PATH}"
    if not cat_id:
        return base
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{urlencode({'catId': cat_id})}"


def fetch_children(client: TmallClient, cat_id: str | None = None) -> dict:
    url = category_url(cat_id)
    resp = client.session.get(
        url,
        headers={
            "x-requested-with": "XMLHttpRequest",
            "referer": "https://sell.publish.tmall.com/tmall/ai/category.htm",
        },
        timeout=30,
    )
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        body = {"_text": (resp.text or "")[:500]}
    return {
        "url": url,
        "http_status": resp.status_code,
        "success": body.get("success") if isinstance(body, dict) else None,
        "count": len(((body.get("data") or {}) if isinstance(body, dict) else {}).get("dataSource") or []),
        "sample": [
            {
                "id": x.get("id"),
                "name": x.get("name"),
                "leaf": x.get("leaf"),
                "path": x.get("path"),
            }
            for x in (
                ((body.get("data") or {}) if isinstance(body, dict) else {}).get(
                    "dataSource"
                )
                or []
            )[:8]
        ],
        "raw_keys": sorted(body.keys()) if isinstance(body, dict) else [],
    }


def walk_by_names(client: TmallClient, names: list[str]) -> list[dict]:
    """按类目名路径级联：一级不传 catId，之后用父 id。"""
    steps = []
    parent = None
    for name in names:
        step = fetch_children(client, parent)
        step["want"] = name
        hit = next(
            (x for x in step["sample"] if x.get("name") == name),
            None,
        )
        # sample 可能不够，再拉全量看名字
        if hit is None:
            url = category_url(parent)
            resp = client.session.get(
                url,
                headers={
                    "x-requested-with": "XMLHttpRequest",
                    "referer": "https://sell.publish.tmall.com/tmall/ai/category.htm",
                },
                timeout=30,
            )
            body = resp.json()
            source = ((body.get("data") or {}).get("dataSource") or [])
            hit = next((x for x in source if x.get("name") == name), None)
            if hit:
                step["hit"] = {
                    "id": hit.get("id"),
                    "name": hit.get("name"),
                    "leaf": hit.get("leaf"),
                    "path": hit.get("path"),
                }
                step["count"] = len(source)
        else:
            step["hit"] = hit
        steps.append(step)
        if not hit:
            break
        if hit.get("leaf"):
            break
        parent = str(hit.get("id"))
    return steps


def main() -> int:
    client = TmallClient()
    client.load_session()
    result: dict = {"whoami": None, "probe_urls": None, "category_walk": None}

    try:
        result["whoami"] = client.whoami()
    except SessionExpiredError as exc:
        result["whoami"] = {"ok": False, "error": str(exc)}
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("session expired", exc)
        return 1

    result["probe_urls"] = client.probe_urls(
        [
            "/",
            "https://sell.publish.tmall.com/tmall/ai/category.htm",
            category_url(),
            "https://myseller.taobao.com/",
        ]
    )

    names = []
    if PREPARE.is_file():
        prep = json.loads(PREPARE.read_text(encoding="utf-8"))
        full = _text((prep.get("task_param") or {}).get("完整类目"))
        names = [p for p in full.replace("／", "/").split(">") if p.strip()]
        result["category_path"] = names
    if names:
        result["category_walk"] = walk_by_names(client, names)
    else:
        result["category_walk"] = [fetch_children(client)]

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    print("whoami_ok", bool(result["whoami"]))
    for row in result["probe_urls"] or []:
        print(
            "probe",
            row.get("status") or row.get("http_status"),
            (row.get("url") or "")[:80],
            row.get("ok"),
            row.get("hint") or row.get("note") or "",
        )
    walk = result.get("category_walk") or []
    for i, step in enumerate(walk):
        hit = step.get("hit") or {}
        print(
            f"cat[{i}]",
            step.get("want"),
            "->",
            hit.get("id"),
            hit.get("name"),
            "leaf=",
            hit.get("leaf"),
            "http=",
            step.get("http_status"),
            "n=",
            step.get("count"),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
