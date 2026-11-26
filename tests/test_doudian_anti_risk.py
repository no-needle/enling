"""抖店上架防风控：检测 / 配置 / 旁路（不打外网）。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from doudian.publish.anti_risk import (
    GOODS_LIST_URL,
    AntiRiskConfig,
    apply_risk_flags,
    browse_before_next_product,
    detect_publish_risk,
    load_anti_risk_config,
    looks_like_publish_risk_text,
    resolve_browse_url,
    simulate_manual_prefetch,
    sleep_after_uploads,
    sleep_publish_interval,
)


def test_looks_like_publish_risk_text():
    msg = (
        "本次商品发布失败，系统检测到您的发品方式可能存在异常，"
        "疑似通过非官方途径操作。"
    )
    assert looks_like_publish_risk_text(msg)
    assert not looks_like_publish_risk_text("类目属性不完整")


def test_detect_publish_risk_from_add_resp():
    report = {
        "block": [
            "addWithSchema: /product/tproduct/addWithSchema 失败: "
            "code=10013 msg=疑似通过非官方途径操作"
        ],
        "add_resp": {
            "code": 10013,
            "msg": "疑似通过非官方途径操作。平台严禁使用非正规技术手段模拟发品",
        },
    }
    hit, reason = detect_publish_risk(report)
    assert hit
    assert "10013" in reason or "非官方" in reason or "非正规" in reason


def test_detect_sku_pic_10013_without_unofficial_text_not_channel_risk():
    """类目不支持 SKU 图的 10013 不应当成发品通道风控。"""
    report = {
        "block": ["不支持 sku_pic"],
        "add_resp": {"code": 10013, "msg": "该商品不支持设置SKU图"},
    }
    hit, _ = detect_publish_risk(report)
    assert not hit


def test_apply_risk_flags():
    report = {
        "block": ["非官方途径操作"],
        "add_resp": {"code": 10013, "msg": "疑似通过非官方途径操作"},
    }
    assert apply_risk_flags(report) is True
    assert report.get("risk_blocked") is True


def test_load_anti_risk_config_defaults(monkeypatch):
    monkeypatch.delenv("DOUDIAN_ANTI_RISK", raising=False)
    monkeypatch.delenv("DOUDIAN_PUBLISH_INTERVAL_MIN_SEC", raising=False)
    monkeypatch.delenv("DOUDIAN_PUBLISH_INTERVAL_MAX_SEC", raising=False)
    monkeypatch.delenv("DOUDIAN_POST_UPLOAD_WAIT_MIN_SEC", raising=False)
    monkeypatch.delenv("DOUDIAN_POST_UPLOAD_WAIT_MAX_SEC", raising=False)
    cfg = load_anti_risk_config()
    assert cfg.enabled is True
    assert cfg.interval_min_sec == 120.0
    assert cfg.interval_max_sec == 240.0
    assert cfg.post_upload_min_sec == 120.0
    assert cfg.post_upload_max_sec == 240.0
    assert cfg.browse_before_next is True


def test_sleep_after_uploads_range():
    cfg = AntiRiskConfig(
        enabled=True,
        post_upload_min_sec=10,
        post_upload_max_sec=20,
        skip_interval_when_dry=True,
    )
    with patch("doudian.publish.anti_risk.time.sleep") as sleep:
        with patch(
            "doudian.publish.anti_risk.random.uniform", return_value=15.0
        ):
            assert sleep_after_uploads(cfg, do_submit=True) == 15.0
    sleep.assert_called_once_with(15.0)


def test_resolve_browse_url_without_pid():
    kind, url = resolve_browse_url(product_id=None)
    assert kind == "list"
    assert url == GOODS_LIST_URL


def test_browse_before_next_product_detail():
    page = MagicMock()
    cfg = AntiRiskConfig(enabled=True, browse_before_next=True)
    with patch(
        "doudian.publish.anti_risk.resolve_browse_url",
        return_value=(
            "detail",
            "https://fxg.jinritemai.com/ffa/g/create?product_id=99",
        ),
    ):
        with patch("doudian.publish.anti_risk.time.sleep"):
            url = browse_before_next_product(
                page, cfg=cfg, product_id="99"
            )
    assert "product_id=99" in url
    page.goto.assert_called_once()


def test_load_anti_risk_config_payload_override(monkeypatch):
    monkeypatch.setenv("DOUDIAN_PUBLISH_INTERVAL_MIN_SEC", "10")
    cfg = load_anti_risk_config(
        {"interval_min_sec": 1, "interval_max_sec": 2, "enabled": True}
    )
    assert cfg.interval_min_sec == 1.0
    assert cfg.interval_max_sec == 2.0


def test_sleep_publish_interval_dry_skip():
    cfg = AntiRiskConfig(
        enabled=True,
        interval_min_sec=300,
        interval_max_sec=600,
        skip_interval_when_dry=True,
    )
    with patch("doudian.publish.anti_risk.time.sleep") as sleep:
        assert sleep_publish_interval(cfg, do_submit=False) == 0.0
        sleep.assert_not_called()


def test_sleep_publish_interval_range():
    cfg = AntiRiskConfig(
        enabled=True,
        interval_min_sec=3,
        interval_max_sec=5,
        skip_interval_when_dry=True,
    )
    with patch("doudian.publish.anti_risk.time.sleep") as sleep:
        with patch(
            "doudian.publish.anti_risk.random.uniform", return_value=4.2
        ):
            got = sleep_publish_interval(cfg, do_submit=True)
    assert got == 4.2
    sleep.assert_called_once_with(4.2)


def test_simulate_manual_prefetch_calls():
    pub = MagicMock()
    pub.can_create_good.return_value = {"code": 0}
    pub.list_products.return_value = {"code": 0}
    pub.client = MagicMock()
    pub.client.get.return_value = {"code": 0}
    cfg = AntiRiskConfig(
        enabled=True,
        simulate_prefetch=True,
        interval_min_sec=0,
        interval_max_sec=0,
    )
    with patch("doudian.publish.anti_risk.time.sleep"):
        tried = simulate_manual_prefetch(pub, cfg=cfg, report={"ok": [], "warn": []})
    assert "canCreateGood" in tried
    assert "list" in tried
    pub.can_create_good.assert_called_once()
    pub.list_products.assert_called_once()
