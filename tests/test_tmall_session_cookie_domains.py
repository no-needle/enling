# -*- coding: utf-8 -*-
"""导出 Session 必须保留 tmall.com，否则发布站 HTTP 会假过浏览器、真挂 requests。"""

from __future__ import annotations

from tmall.session.import_cookies import cookies_to_session_payload, filter_tmall_cookies


def test_cookies_to_session_payload_keeps_tmall_publish_cookies():
    raw = [
        {
            "name": "cookie2",
            "value": "taobao_sess",
            "domain": ".taobao.com",
            "path": "/",
        },
        {
            "name": "unb",
            "value": "123",
            "domain": ".taobao.com",
            "path": "/",
        },
        {
            "name": "XSRF-TOKEN",
            "value": "pub_xsrf",
            "domain": "sell.publish.tmall.com",
            "path": "/",
        },
        {
            "name": "cookie2",
            "value": "tmall_sess",
            "domain": ".tmall.com",
            "path": "/",
        },
        {
            "name": "noise",
            "value": "1",
            "domain": ".example.com",
            "path": "/",
        },
    ]
    filtered = filter_tmall_cookies(raw)
    payload = cookies_to_session_payload(filtered)
    domains = {str(c.get("domain") or "") for c in payload["cookies"]}
    names_by_domain = {
        (c["name"], c["domain"]) for c in payload["cookies"]
    }
    assert "sell.publish.tmall.com" in domains
    assert ".tmall.com" in domains
    assert ("XSRF-TOKEN", "sell.publish.tmall.com") in names_by_domain
    assert ("cookie2", ".tmall.com") in names_by_domain
    assert ".example.com" not in domains
