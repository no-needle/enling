"""天猫上传风控：结构化保留验证票据、停止回退上传、店铺级冷却状态。"""

import json

import pytest

from applications.tmall_publish.src.workflow import (
    _active_upload_risk_block,
    _record_upload_risk_block,
)


class _Response:
    def __init__(self, body):
        self.status_code = 200
        self._body = body

    def json(self):
        return self._body


class _Session:
    def __init__(self, body):
        self.body = body
        self.cookies = {}

    def post(self, *args, **kwargs):
        return _Response(self.body)


class _Client:
    domain = "sell.publish.tmall.com"
    timeout = 30

    def __init__(self, body):
        self.session = _Session(body)

    def _default_headers(self):
        return {}

    def _abs_url(self, url):
        return "https://" + self.domain + url


def _validation_body(url):
    return {
        "success": False,
        "ret": [
            "FAIL_SYS_USER_VALIDATE",
            "RGV587_ERROR::SM::哎哟喂,被挤爆啦,请稍后重试",
        ],
        "data": {"url": url},
    }


def test_stream_upload_preserves_full_punish_url_in_typed_error(tmp_path):
    from tmall.publish.upload import UploadValidationError, upload_image_stream

    long_url = (
        "https://stream-upload.taobao.com//api/upload.api/_____tmd_____/punish"
        "?x5secdata=" + "A" * 900
    )
    path = tmp_path / "main.jpg"
    path.write_bytes(b"not-a-real-jpeg-but-upload-only-needs-a-file")

    with pytest.raises(UploadValidationError) as raised:
        upload_image_stream(_Client(_validation_body(long_url)), path)

    error = raised.value
    assert error.source == "stream-upload"
    assert error.http_status == 200
    assert error.punish_url == long_url
    assert error.ret == _validation_body(long_url)["ret"]
    # 异常文本本身不展开整段验证票据，完整值只放结构化属性。
    assert "x5secdata=" not in str(error)


def test_local_upload_validation_is_detected_before_code_check(tmp_path):
    from tmall.publish.upload import UploadValidationError, upload_image_local

    path = tmp_path / "small.jpg"
    path.write_bytes(b"x")
    body = {
        "code": 100,
        "ret": ["FAIL_SYS_USER_VALIDATE"],
        "data": {"url": "https://sell.publish.tmall.com/punish?x5secdata=full-ticket"},
    }
    with pytest.raises(UploadValidationError) as raised:
        upload_image_local(_Client(body), path)
    assert raised.value.source == "uploadImage"
    assert raised.value.punish_url == body["data"]["url"]


def test_upload_main_image_does_not_fall_back_after_validation(monkeypatch):
    from tmall.publish import upload

    validation = upload.UploadValidationError(
        "平台要求用户验证",
        source="stream-upload",
        ret=["FAIL_SYS_USER_VALIDATE"],
        punish_url="https://example.invalid/punish?x5secdata=full",
    )
    monkeypatch.setattr(upload, "upload_image_stream", lambda *a, **k: (_ for _ in ()).throw(validation))
    monkeypatch.setattr(
        upload,
        "upload_image_local",
        lambda *a, **k: pytest.fail("上传要求验证后不应再调用备用上传接口"),
    )
    with pytest.raises(upload.UploadValidationError):
        upload.upload_main_image(None, "main.jpg")


def test_upload_risk_block_roundtrip_and_shop_isolation(tmp_path):
    session_path = tmp_path / "abc.tmall_session.json"
    full_url = "https://stream-upload.taobao.com/punish?x5secdata=" + "Z" * 700
    state_path, blocked_until = _record_upload_risk_block(
        session_path,
        ret=["FAIL_SYS_USER_VALIDATE", "RGV587_ERROR::SM"],
        punish_url=full_url,
        slot="detail",
        cooldown_sec=600,
        record_id="rec-test",
        now=1000,
    )

    assert state_path == tmp_path / "abc.tmall_session.upload_risk.json"
    assert blocked_until == 1600
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["punish_url"] == full_url
    assert saved["slot"] == "detail"
    assert saved["record_id"] == "rec-test"
    assert saved["ret"] == ["FAIL_SYS_USER_VALIDATE", "RGV587_ERROR::SM"]

    active = _active_upload_risk_block(session_path, now=1599)
    assert active and active["punish_url"] == full_url
    assert _active_upload_risk_block(session_path, now=1600) is None
    # 不同店铺的 Session 各有一份冷却，互不串扰。
    assert _active_upload_risk_block(tmp_path / "other.tmall_session.json", now=1001) is None
    # 损坏的风控状态文件视为无阻塞，不应把整个任务卡死。
    (tmp_path / "broken.tmall_session.upload_risk.json").write_text("{bad", encoding="utf-8")
    assert _active_upload_risk_block(tmp_path / "broken.tmall_session.json", now=1001) is None
