"""browser 公共包单测。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from common.browser import (
    BrowserSessionError,
    build_session_payload,
    filter_cookies_by_domain,
    import_from_cookie_header,
    parse_cookie_header,
)


def test_parse_and_filter():
    raw = parse_cookie_header(
        "Cookie: BI-token=t; rsid=r",
        default_domain=".ecbis.cn",
    )
    got = filter_cookies_by_domain(raw, "ecbis.cn")
    assert {c["name"] for c in got} == {"BI-token", "rsid"}


def test_build_session_payload_requires_token():
    cookies = parse_cookie_header("a=1; b=2", default_domain=".ecbis.cn")
    with pytest.raises(BrowserSessionError):
        build_session_payload(
            cookies,
            domain_filter="ecbis.cn",
            token_cookie_name="BI-token",
        )


def test_import_from_cookie_header(tmp_path: Path):
    path, payload = import_from_cookie_header(
        "BI-token=abc; rsid=xyz",
        out=tmp_path / "s.json",
        domain_filter="ecbis.cn",
        required_cookie_names=["rsid"],
    )
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["token"] == "abc"
    assert data["meta"]["source"] == "cookie-header"
