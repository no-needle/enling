# -*- coding: utf-8 -*-
"""登录刷新后的会话重载（2026-12-07 修）。

bug
---
``ensure_login`` 走浏览器登录时用的是**它自己的** ``PddClient``：新 Cookie 只写进
Session 文件，调用方手里那个 ``cli`` 还是旧会话。而 ``_prepare_client`` 原来只比
**Cookie 条数**来决定要不要 ``load_session()``：

    if fresh and fresh != cookies:      # 条数一样就不重读
        cli.load_session()

浏览器重登最常见的结果恰恰是「同名 Cookie 换值、条数不变」——于是判定"没变"，
发布继续拿过期 PASS_ID 跑，紧接着报 ``43001 会话已过期``，而日志里
``mode=browser-login`` 一切正常，极难排查。

修复后
------
``mode`` 以 ``browser`` 开头（``browser-login`` / ``browser``）就**无条件重读**；
条数变化的重载逻辑保留（兼容 ``reuse`` 分支下别的进程刷新了文件）。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from pdd.session import prepare
from applications.pdd_publish.src.workflow import AutoRunOptions


class _FakeClient:
    """只实现 _prepare_client 用到的那几个成员。

    第一次 ``load_session`` 拿到磁盘上的**旧** Cookie，之后拿到**新**的
    （用于模拟「值全换、条数不变」）。
    """

    old_values = ("PASS_ID=old", "SUB_PASS_ID=old")
    new_values = ("PASS_ID=new", "SUB_PASS_ID=new")

    instances: list["_FakeClient"] = []

    def __init__(self, *args, **kwargs):
        self.session_path = Path("fake_session.json")
        self.loads = 0
        self.session = SimpleNamespace(cookies=list(self.old_values))
        _FakeClient.instances.append(self)

    def load_session(self, path=None) -> None:  # noqa: ARG002 - 与真实签名保持一致
        self.loads += 1
        values = self.old_values if self.loads == 1 else self.new_values
        self.session = SimpleNamespace(cookies=list(values))


class _FakeStore:
    def exists(self, _text) -> bool:
        return True

    def list_accounts(self) -> list:
        return []


@pytest.fixture(autouse=True)
def _patch_env(monkeypatch):
    _FakeClient.instances = []
    # 这里只验证登录后重载磁盘会话，不应连接开发者真实浏览器。模拟同步完成后的边界。
    monkeypatch.setattr(prepare, "_ensure_browser", lambda *args, **kwargs: {"launched": False})
    monkeypatch.setattr(prepare, "_sync_cookies_to_browser", lambda *args, **kwargs: {"ok": True})
    monkeypatch.setattr(prepare, "PddClient", _FakeClient)
    monkeypatch.setattr("pdd.session.store.AccountStore", _FakeStore)


def _run_prepare(monkeypatch, *, mode: str, cookie_count: int, probe=None) -> _FakeClient:
    def fake_ensure_login(**_kwargs):
        summary = {"ok": True, "mode": mode, "cookie_count": cookie_count}
        if probe is not None:
            summary["probe"] = probe
        return summary

    # _prepare_client 内部是「函数级 import」，patch 模块属性即可生效；
    # 用 monkeypatch 而不是直接改 __dict__，避免测试之间互相污染。
    monkeypatch.setattr("pdd.login.ensure_login", fake_ensure_login)

    opts = AutoRunOptions(shop="测试店", auto_login=True)
    return prepare._prepare_client(opts, "测试店")


def test_browser_login_reloads_even_when_cookie_count_is_unchanged(monkeypatch):
    """值全换、条数不变 → 必须重读，否则继续用旧票据。"""
    client = _run_prepare(monkeypatch, mode="browser-login", cookie_count=2)

    assert client.loads == 2, "浏览器登录后必须重新加载会话文件"
    assert client.session.cookies == list(_FakeClient.new_values)


def test_browser_mode_without_login_suffix_also_reloads(monkeypatch):
    """``browser`` / ``browser-login`` 两种写法都要覆盖。"""
    client = _run_prepare(monkeypatch, mode="browser", cookie_count=2)

    assert client.loads == 2


def test_reuse_mode_does_not_reload(monkeypatch):
    """探针证明会话还有效（mode=reuse）→ 文件没动，不必多读一次。"""
    client = _run_prepare(monkeypatch, mode="reuse", cookie_count=2)

    assert client.loads == 1


def test_cookie_count_change_still_triggers_reload(monkeypatch):
    """条数变化的重载逻辑要保留（别的进程刷新过文件时会走到这里）。"""
    client = _run_prepare(monkeypatch, mode="reuse", cookie_count=5)

    assert client.loads == 2
