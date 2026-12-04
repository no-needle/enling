"""多账号 Session 仓库（pdd.session.store）+ Cookie 守护（watcher）。

纯本地文件操作，不打外网；watcher 的 CDP 抓取用 monkeypatch 替换。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pdd.session.store import (
    STATUS_ACTIVE,
    STATUS_EXPIRED,
    AccountStore,
    cookie_fingerprint,
    mask_token,
    merge_cookies,
    normalize_alias,
)


@pytest.fixture()
def store(tmp_path: Path) -> AccountStore:
    return AccountStore(root=tmp_path / "sessions")


def _cookie(name: str, value: str) -> dict:
    return {"name": name, "value": value, "domain": ".pinduoduo.com", "path": "/"}


# ─────────────────────────────────────────────────── 纯函数


def test_normalize_alias_keeps_chinese_and_strips_unsafe():
    assert normalize_alias("  哇爱-旗舰店  ") == "哇爱-旗舰店"
    assert normalize_alias("a/b:c*d") == "a_b_c_d"
    assert len(normalize_alias("x" * 200)) == 48
    with pytest.raises(ValueError):
        normalize_alias("   ")


def test_mask_token():
    assert mask_token("pass-aaaa-bbbb") == "pass...bbbb"
    assert mask_token("short") == "***"
    assert mask_token(None) == ""


def test_cookie_fingerprint_ignores_order():
    a = [_cookie("PASS_ID", "1"), _cookie("JSESSIONID", "j")]
    b = [_cookie("JSESSIONID", "j"), _cookie("PASS_ID", "1")]
    assert cookie_fingerprint(a) == cookie_fingerprint(b)
    assert cookie_fingerprint(a) != cookie_fingerprint([_cookie("PASS_ID", "2")])


def test_merge_cookies_keeps_both_sides():
    existing = [_cookie("PASS_ID", "old"), _cookie("SUB_PASS_ID", "s1")]
    incoming = [_cookie("PASS_ID", "new"), _cookie("api_uid", "u1")]
    merged = {c["name"]: c["value"] for c in merge_cookies(existing, incoming)}
    assert merged == {"PASS_ID": "new", "SUB_PASS_ID": "s1", "api_uid": "u1"}


# ─────────────────────────────────────────────────── 仓库


def test_import_cookie_header_writes_file_and_index(store: AccountStore):
    meta = store.import_cookie_header(
        "哇爱-旗舰店",
        "PASS_ID=pass-aaaa-bbbb; SUB_PASS_ID=s-1; JSESSIONID=j-1",
        shop_name="哇爱旗舰店",
        cdp_url="http://127.0.0.1:9222",
    )
    payload = json.loads(Path(meta.session_file).read_text(encoding="utf-8"))
    assert payload["token"] == "pass-aaaa-bbbb"
    assert len(payload["cookies"]) == 3

    index = json.loads((store.root / "accounts.json").read_text(encoding="utf-8"))
    assert index["default"] == "哇爱-旗舰店"
    entry = index["accounts"]["哇爱-旗舰店"]
    # 索引里只存脱敏 token
    assert entry["token"] == "pass...bbbb"
    assert entry["cookies"] if "cookies" in entry else True
    assert entry["cookie_count"] == 3
    assert entry["cdp_url"] == "http://127.0.0.1:9222"


def test_two_accounts_are_isolated(store: AccountStore):
    store.import_cookie_header("店A", "PASS_ID=pass-a")
    store.import_cookie_header("店B", "PASS_ID=pass-b")
    a = json.loads(Path(store.get("店A").session_file).read_text(encoding="utf-8"))
    b = json.loads(Path(store.get("店B").session_file).read_text(encoding="utf-8"))
    assert a["token"] == "pass-a"
    assert b["token"] == "pass-b"
    assert len(store.list_accounts()) == 2


def test_revision_increments_and_json_stays_valid(store: AccountStore):
    store.import_cookie_header("店A", "PASS_ID=p0")
    for i in range(5):
        store.write_payload("店A", {"cookies": [_cookie("PASS_ID", f"p{i}")]})
    payload = store.load_payload("店A")
    assert payload["revision"] == 6
    json.loads(Path(store.get("店A").session_file).read_text(encoding="utf-8"))


def test_set_default_and_remove(store: AccountStore):
    store.import_cookie_header("店A", "PASS_ID=p")
    store.import_cookie_header("店B", "PASS_ID=q")
    store.set_default("店B")
    assert store.default_alias() == "店B"
    with pytest.raises(FileNotFoundError):
        store.set_default("不存在")

    assert store.remove("店B") is True
    assert store.get("店B") is None
    assert store.default_alias() == ""


def test_list_recovers_orphan_session_file(tmp_path: Path):
    store = AccountStore(root=tmp_path / "s")
    orphan = tmp_path / "s" / "孤儿店.json"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_text(
        json.dumps({"token": "t", "cookies": [_cookie("PASS_ID", "t")]}, ensure_ascii=False),
        encoding="utf-8",
    )
    metas = {m.alias: m for m in store.list_accounts()}
    assert "孤儿店" in metas
    assert metas["孤儿店"].cookie_count == 1


def test_status_written_into_session_file(store: AccountStore):
    store.import_cookie_header("店A", "PASS_ID=p")
    store.write_payload("店A", {"cookies": [_cookie("PASS_ID", "p")]}, status=STATUS_EXPIRED,
                        error="302 to login")
    payload = store.load_payload("店A")
    assert payload["status"] == STATUS_EXPIRED
    assert "302" in payload["last_error"]
    assert store.get("店A").status == STATUS_EXPIRED


# ─────────────────────────────────────────── Cookie 守护（watcher）


def test_watcher_skips_write_when_unchanged(monkeypatch: pytest.MonkeyPatch, store: AccountStore):
    from pdd.session.watcher import CookieWatcher, WatchTarget

    store.import_cookie_header("店A", "PASS_ID=v1; JSESSIONID=j")
    payload = [_cookie("PASS_ID", "v1"), _cookie("JSESSIONID", "j")]
    monkeypatch.setattr("pdd.session.watcher.fetch_cookies_via_cdp", lambda cdp, **kw: list(payload))

    watcher = CookieWatcher([WatchTarget("店A", "http://127.0.0.1:9222")], store=store, interval_sec=1)
    result = watcher.tick()[0]
    assert result["ok"] is True
    assert result["changed"] is False       # 指纹一致 → 不写盘


def test_watcher_merges_and_writes_on_change(monkeypatch: pytest.MonkeyPatch, store: AccountStore):
    from pdd.session.watcher import CookieWatcher, WatchTarget

    store.import_cookie_header("店A", "PASS_ID=v1")
    state = {"cookies": [_cookie("PASS_ID", "v1")]}
    monkeypatch.setattr("pdd.session.watcher.fetch_cookies_via_cdp", lambda cdp, **kw: list(state["cookies"]))

    watcher = CookieWatcher([WatchTarget("店A", "9222")], store=store, interval_sec=1)
    watcher.tick()
    # 磁盘上补一个接口独有的 Cookie，浏览器那份不含它 → 合并后要保留
    store.write_payload("店A", {"cookies": [_cookie("PASS_ID", "v1"), _cookie("api_uid", "u1")]}, merge=True)
    state["cookies"] = [_cookie("PASS_ID", "v2")]
    result = watcher.tick()[0]
    assert result["changed"] is True

    values = {c["name"]: c["value"] for c in store.load_payload("店A")["cookies"]}
    assert values["PASS_ID"] == "v2"
    assert values["api_uid"] == "u1"


def test_watcher_marks_expired_when_no_pass_id(monkeypatch: pytest.MonkeyPatch, store: AccountStore):
    from pdd.session.watcher import CookieWatcher, WatchTarget

    store.import_cookie_header("店A", "PASS_ID=p")
    monkeypatch.setattr("pdd.session.watcher.fetch_cookies_via_cdp", lambda cdp, **kw: [_cookie("x", "y")])
    watcher = CookieWatcher([WatchTarget("店A", "9222")], store=store, interval_sec=1)
    assert watcher.tick()[0]["ok"] is False
    assert store.get("店A").status == STATUS_EXPIRED


def test_parse_watch_targets_port_shorthand():
    from pdd.session.watcher import parse_watch_targets

    targets = parse_watch_targets(["店A=9222", "店B=http://127.0.0.1:9223", "店C"])
    assert targets[0].cdp_url == "http://127.0.0.1:9222"
    assert targets[1].cdp_url == "http://127.0.0.1:9223"
    assert targets[2].cdp_url == ""


def test_watcher_status_active_on_success(monkeypatch: pytest.MonkeyPatch, store: AccountStore):
    from pdd.session.watcher import CookieWatcher, WatchTarget

    store.import_cookie_header("店A", "PASS_ID=p")
    monkeypatch.setattr(
        "pdd.session.watcher.fetch_cookies_via_cdp",
        lambda cdp, **kw: [_cookie("PASS_ID", "p2")],
    )
    watcher = CookieWatcher([WatchTarget("店A", "9222")], store=store, interval_sec=1)
    watcher.tick()
    assert store.get("店A").status == STATUS_ACTIVE
