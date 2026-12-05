"""模拟飞书单条查询，验证天猫商品字段原样传给下游。"""

import pytest  # 参数化执行中英文平台名。

from apps.feishu import prepare_product


@pytest.mark.parametrize("platform", ["tmall", "天猫"])
def test_prepare_tmall(platform, monkeypatch):
    fields = {"产品名称": "示例商品", "规格": ["红"]}

    class FakeClient:
        def get_record(self, app_token, table, record):
            assert (app_token, table, record) == ("mock-app", "mock-table", "mock-record")
            return {"record": {"fields": fields}}

    monkeypatch.setattr(prepare_product, "load_envs", lambda name: None)
    monkeypatch.setenv("TMALL_FEISHU_APP_TOKEN", "mock-app")
    monkeypatch.setenv("TMALL_FEISHU_PRODUCT_TABLE", "mock-table")
    monkeypatch.setattr(prepare_product, "build_bitable_client", lambda **_: FakeClient())
    assert prepare_product.run({"platform": platform, "source": {"record_id": "mock-record"}}) == {
        "ok": True, "task_param": fields,
    }


def test_prepare_tmall_missing_config_keeps_message(monkeypatch):
    monkeypatch.setattr(prepare_product, "load_envs", lambda name: None)
    monkeypatch.delenv("TMALL_FEISHU_APP_TOKEN", raising=False)
    monkeypatch.delenv("TMALL_FEISHU_PRODUCT_TABLE", raising=False)
    out = prepare_product.run({"platform": "tmall", "source": {"record_id": "mock-record"}})
    assert out["ok"] is False
    assert "缺少天猫飞书商品表配置" in out["error"]
