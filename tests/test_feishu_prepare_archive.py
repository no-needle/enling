"""验证归档商品不会重复发布，关联表错误也不会被误判为已上架。"""

# Mock 模拟飞书客户端，避免单测访问线上表。
from unittest.mock import Mock

# pytest 参数化覆盖不可信的历史记录。
import pytest

from applications.feishu_prepare_product import main as app


@pytest.fixture
def history(monkeypatch):
    client = Mock()
    monkeypatch.setattr(app, "build_bitable_client", lambda **kw: client)
    monkeypatch.setenv("DOUDIAN_FEISHU_APP_TOKEN", "test")
    monkeypatch.setenv("DOUDIAN_FEISHU_PRODUCT_TABLE", "main")
    monkeypatch.setenv("DOUDIAN_FEISHU_PRODUCT_HISTORY_TABLE", "archive")
    client.get_record.side_effect = app.FeishuApiError("RecordIdNotFound", code=1254043)
    client.list_records.return_value = [{"fields": {
        "链接编号": "L1", "销售渠道": "抖音", "销售店铺": "示例_抖音",
        "上架状态": "已上架", "商品ID": "123",
    }}]
    return client


SOURCE = {"record_id": "recOld", "link_no": "L1", "channel": "抖音", "shop": "示例"}


def test_archived(history):
    result = app.run({"source": SOURCE})
    assert result["ok"] and result["report"]["skipped"]
    assert "task_param" not in result


@pytest.mark.parametrize("change", [{"商品ID": ""}, {"销售店铺": "其他"}, {"销售渠道": "其他"},
                                    {"上架状态": "审核中"}, {"链接编号": "L2"}])
def test_unconfirmed(history, change):
    history.list_records.return_value[0]["fields"].update(change)
    assert app.run(SOURCE)["ok"] is False


def test_duplicate(history):
    history.list_records.return_value *= 2
    assert app.run(SOURCE)["ok"] is False


def test_retry(history):
    history.list_records.side_effect = app.FeishuApiError("busy", code=1254290)
    assert app.run(SOURCE)["retryable"]
