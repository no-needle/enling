"""Session 导出：mock context.cookies → 落盘（不写真实仓库路径外的敏感内容）。"""

from pathlib import Path

import pytest

from tmall.publish.category_page import PublishError
from tmall.publish.session_sync import export_session_from_page


class _FakeContext:
    def __init__(self, cookies):
        self._cookies = cookies

    def cookies(self):
        return list(self._cookies)


class _FakePage:
    def __init__(self, cookies):
        self.context = _FakeContext(cookies)


def test_export_session_writes_payload(tmp_path: Path):
    cookies = [
        {"name": "cookie2", "value": "abc", "domain": ".taobao.com", "path": "/"},
        {"name": "unb", "value": "123", "domain": ".taobao.com", "path": "/"},
    ]
    path = tmp_path / "sess.json"
    out = export_session_from_page(_FakePage(cookies), session_path=path)
    assert out["ok"] is True
    assert Path(out["path"]) == path
    text = path.read_text(encoding="utf-8")
    assert "cookie2" in text
    assert "sell.publish.tmall.com" in text


def test_export_session_missing_login_cookie(tmp_path: Path):
    cookies = [
        {"name": "cna", "value": "x", "domain": ".taobao.com", "path": "/"},
    ]
    with pytest.raises(PublishError, match="Session"):
        export_session_from_page(
            _FakePage(cookies), session_path=tmp_path / "bad.json"
        )


def test_export_session_no_context():
    class NoCtx:
        pass

    with pytest.raises(PublishError, match="context"):
        export_session_from_page(NoCtx())
