"""飞书素材下载：mock HTTP。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from common.feishu.auth import FeishuApiError
from common.feishu.media import FeishuMediaClient


def test_download_file_writes_bytes(tmp_path: Path):
    client = FeishuMediaClient(app_id="id", app_secret="sec")
    client.auth.get_tenant_access_token = MagicMock(return_value="tok")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.headers = {"Content-Type": "application/zip"}
    mock_resp.iter_content = MagicMock(return_value=[b"PK\x03\x04data"])
    mock_resp.__enter__ = MagicMock(return_value=mock_resp)
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch.object(client.session, "get", return_value=mock_resp) as get:
        out = client.download_file("ftoken", tmp_path / "a.zip")
    assert out.is_file()
    assert out.read_bytes().startswith(b"PK")
    assert "medias/ftoken/download" in get.call_args[0][0]


def test_download_rejects_empty_token(tmp_path: Path):
    client = FeishuMediaClient(app_id="id", app_secret="sec")
    with pytest.raises(FeishuApiError, match="file_token"):
        client.download_file("", tmp_path / "x.zip")


def test_download_retries_on_timeout_then_ok(tmp_path: Path):
    client = FeishuMediaClient(
        app_id="id",
        app_secret="sec",
        max_retries=2,
        retry_backoff_sec=0,
    )
    client.auth.get_tenant_access_token = MagicMock(return_value="tok")

    ok = MagicMock()
    ok.status_code = 200
    ok.headers = {"Content-Type": "application/octet-stream"}
    ok.iter_content = MagicMock(return_value=[b"abc"])

    with patch.object(
        client.session,
        "get",
        side_effect=[requests.ReadTimeout("t1"), ok],
    ) as get:
        out = client.download_file("ftoken", tmp_path / "b.bin")
    assert out.read_bytes() == b"abc"
    assert get.call_count == 2


def test_download_retries_when_response_body_ends_early(tmp_path: Path):
    client = FeishuMediaClient(app_id="id", app_secret="sec", max_retries=1, retry_backoff_sec=0)
    client.auth.get_tenant_access_token = MagicMock(return_value="tok")

    def broken_stream():
        yield b"partial"
        raise requests.exceptions.ChunkedEncodingError("incomplete body")

    broken = MagicMock(status_code=200, headers={"Content-Type": "application/zip"})
    broken.iter_content.return_value = broken_stream()
    complete = MagicMock(status_code=200, headers={"Content-Type": "application/zip"})
    complete.iter_content.return_value = [b"complete"]
    with patch.object(client.session, "get", side_effect=[broken, complete]) as get:
        out = client.download_file("ftoken", tmp_path / "zip.bin")
    assert out.read_bytes() == b"complete"
    assert get.call_count == 2


def test_download_timeout_becomes_feishu_api_error(tmp_path: Path):
    client = FeishuMediaClient(
        app_id="id",
        app_secret="sec",
        max_retries=1,
        retry_backoff_sec=0,
    )
    client.auth.get_tenant_access_token = MagicMock(return_value="tok")
    with patch.object(
        client.session,
        "get",
        side_effect=requests.ReadTimeout("boom"),
    ):
        with pytest.raises(FeishuApiError, match="已重试"):
            client.download_file("ftoken", tmp_path / "c.bin")
