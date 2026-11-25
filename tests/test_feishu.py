"""飞书多维表公共库单测：mock 开放平台，不打外网。"""

from __future__ import annotations

import json

import responses

from common.feishu.auth import FeishuAuth, FeishuApiError
from common.feishu.bitable import BitableClient


@responses.activate
def test_get_tenant_access_token_caches():
    responses.add(
        responses.POST,
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"code": 0, "msg": "ok", "tenant_access_token": "t-abc", "expire": 7200},
        status=200,
    )
    auth = FeishuAuth(app_id="cli_x", app_secret="sec_y")
    assert auth.get_tenant_access_token() == "t-abc"
    assert auth.get_tenant_access_token() == "t-abc"
    assert len(responses.calls) == 1


@responses.activate
def test_list_records_sends_bearer_and_paginates_once():
    responses.add(
        responses.POST,
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"code": 0, "tenant_access_token": "t-1", "expire": 7200},
        status=200,
    )
    responses.add(
        responses.GET,
        "https://open.feishu.cn/open-apis/bitable/v1/apps/appT/tables/tblT/records",
        json={
            "code": 0,
            "data": {
                "items": [{"record_id": "rec1", "fields": {"名称": "a"}}],
                "page_token": "",
                "has_more": False,
                "total": 1,
            },
        },
        status=200,
    )
    client = BitableClient(app_id="cli_x", app_secret="sec_y")
    items = client.list_records("appT", "tblT")
    assert items[0]["record_id"] == "rec1"
    assert responses.calls[1].request.headers["Authorization"] == "Bearer t-1"


@responses.activate
def test_batch_create_records_posts_json():
    responses.add(
        responses.POST,
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"code": 0, "tenant_access_token": "t-1", "expire": 7200},
        status=200,
    )
    responses.add(
        responses.POST,
        "https://open.feishu.cn/open-apis/bitable/v1/apps/appT/tables/tblT/records/batch_create",
        json={"code": 0, "data": {"records": [{"record_id": "recN"}]}},
        status=200,
    )
    client = BitableClient(app_id="cli_x", app_secret="sec_y")
    out = client.batch_create_records("appT", "tblT", [{"fields": {"名称": "x"}}])
    assert out["records"][0]["record_id"] == "recN"
    body = json.loads(responses.calls[1].request.body)
    assert body["records"][0]["fields"]["名称"] == "x"


def _mock_token() -> None:
    responses.add(
        responses.POST,
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"code": 0, "tenant_access_token": "t-1", "expire": 7200},
        status=200,
    )


@responses.activate
def test_create_record_posts_fields():
    _mock_token()
    responses.add(
        responses.POST,
        "https://open.feishu.cn/open-apis/bitable/v1/apps/appT/tables/tblT/records",
        json={"code": 0, "data": {"record": {"record_id": "recNew", "fields": {"名称": "x"}}}},
        status=200,
    )
    client = BitableClient(app_id="cli_x", app_secret="sec_y")
    out = client.create_record("appT", "tblT", {"名称": "x"})
    assert out["record"]["record_id"] == "recNew"
    body = json.loads(responses.calls[1].request.body)
    assert body["fields"]["名称"] == "x"


@responses.activate
def test_get_record_by_id():
    _mock_token()
    responses.add(
        responses.GET,
        "https://open.feishu.cn/open-apis/bitable/v1/apps/appT/tables/tblT/records/rec1",
        json={"code": 0, "data": {"record": {"record_id": "rec1", "fields": {"名称": "a"}}}},
        status=200,
    )
    client = BitableClient(app_id="cli_x", app_secret="sec_y")
    out = client.get_record("appT", "tblT", "rec1")
    assert out["record"]["fields"]["名称"] == "a"


@responses.activate
def test_update_record_puts_fields():
    _mock_token()
    responses.add(
        responses.PUT,
        "https://open.feishu.cn/open-apis/bitable/v1/apps/appT/tables/tblT/records/rec1",
        json={"code": 0, "data": {"record": {"record_id": "rec1", "fields": {"名称": "b"}}}},
        status=200,
    )
    client = BitableClient(app_id="cli_x", app_secret="sec_y")
    out = client.update_record("appT", "tblT", "rec1", {"名称": "b"})
    assert out["record"]["fields"]["名称"] == "b"
    body = json.loads(responses.calls[1].request.body)
    assert body["fields"]["名称"] == "b"


@responses.activate
def test_delete_record_by_id():
    _mock_token()
    responses.add(
        responses.DELETE,
        "https://open.feishu.cn/open-apis/bitable/v1/apps/appT/tables/tblT/records/rec1",
        json={"code": 0, "data": {"deleted": True, "record_id": "rec1"}},
        status=200,
    )
    client = BitableClient(app_id="cli_x", app_secret="sec_y")
    out = client.delete_record("appT", "tblT", "rec1")
    assert out.get("deleted") is True or out.get("record_id") == "rec1"
    assert responses.calls[1].request.method == "DELETE"


@responses.activate
def test_feishu_api_error_on_nonzero_code():
    responses.add(
        responses.POST,
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        json={"code": 999, "msg": "bad app"},
        status=200,
    )
    auth = FeishuAuth(app_id="cli_x", app_secret="sec_y")
    try:
        auth.get_tenant_access_token()
        assert False, "expected FeishuApiError"
    except FeishuApiError as exc:
        assert exc.code == 999
