"""飞书群 Webhook（responses mock，不打外网）。"""

from __future__ import annotations

import json

import pytest
import responses

from common.feishu.webhook import (
    FeishuWebhookClient,
    FeishuWebhookError,
    notify_text,
    resolve_webhook_url,
)

HOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/mock-token"


def test_resolve_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", HOOK)
    monkeypatch.delenv("FEISHU_WEBHOOK_ALERT", raising=False)
    assert resolve_webhook_url() == HOOK
    assert resolve_webhook_url("alert") == HOOK


def test_resolve_named_channel(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://default.example/hook")
    monkeypatch.setenv("FEISHU_WEBHOOK_ALERT", HOOK)
    assert resolve_webhook_url("alert") == HOOK
    assert resolve_webhook_url("ALERT") == HOOK


def test_resolve_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("FEISHU_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("FEISHU_WEBHOOK_ALERT", raising=False)
    with pytest.raises(FeishuWebhookError, match="未配置"):
        resolve_webhook_url()


@responses.activate
def test_send_text_ok(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", HOOK)
    responses.add(
        responses.POST,
        HOOK,
        json={"code": 0, "msg": "success"},
        status=200,
    )
    out = FeishuWebhookClient().send_text("hello")
    assert out["code"] == 0
    body = json.loads(responses.calls[0].request.body.decode("utf-8"))
    assert body["msg_type"] == "text"
    assert body["content"]["text"] == "hello"


@responses.activate
def test_send_post_and_biz_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", HOOK)
    responses.add(
        responses.POST,
        HOOK,
        json={"code": 19001, "msg": "param err"},
        status=200,
    )
    with pytest.raises(FeishuWebhookError, match="19001"):
        FeishuWebhookClient().send_post("标题", ["行1", "行2"])


def test_notify_text_strict_false(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("FEISHU_WEBHOOK_URL", raising=False)
    assert notify_text("x", strict=False) is None


def test_cli_notify(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", HOOK)
    with responses.RequestsMock(assert_all_requests_are_fired=True) as rsps:
        rsps.add(
            responses.POST,
            HOOK,
            json={"code": 0, "msg": "success"},
            status=200,
        )
        from common.feishu.__main__ import main

        assert main(["notify", "--text", "cli-ok"]) == 0
