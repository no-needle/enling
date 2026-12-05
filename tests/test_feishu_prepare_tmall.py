"""天猫 prepare：展开关联规格/属性（复用抖店 loader）。"""

import pytest

from apps.feishu import prepare_product


@pytest.mark.parametrize("platform", ["tmall", "天猫"])
def test_prepare_tmall_expands_specs(platform, monkeypatch):
    shaped = {
        "链接长标题": "示例",
        "完整类目": "母婴>本色刀纸",
        "品牌": "哇爱",
        "规格模版名称": "本色刀纸_天猫_规格",
        "属性模版表": [{"link": "https://x", "text": "t"}],
        "记录id": "mock-record",
    }
    with_specs = {
        **shaped,
        "上架属性": {"是否有护翼": "否"},
        "规格模板_list": {"大卷": {"价格": 19.9, "现货库存": 10}},
        "素材主图": [{"name": "a.jpg", "attachmentToken": "tok"}],
    }

    class FakeLoader:
        def get_product_record(self, record_id):
            assert record_id == "mock-record"
            return {
                "id": "mock-record",
                "fields": {
                    **shaped,
                    "素材主图": with_specs["素材主图"],
                },
            }

        def ensure_product_attrs(self, product):
            product = dict(product)
            product["上架属性"] = with_specs["上架属性"]
            return product

        def ensure_product_specs(self, product, enable_code=False):
            product = dict(product)
            product["规格模板_list"] = with_specs["规格模板_list"]
            return product

    monkeypatch.setattr(prepare_product, "load_envs", lambda *a, **k: None)
    monkeypatch.setenv("TMALL_FEISHU_APP_TOKEN", "mock-app")
    monkeypatch.setenv("TMALL_FEISHU_PRODUCT_TABLE", "mock-table")
    monkeypatch.setenv("TMALL_FEISHU_SPEC_TABLE", "mock-spec")
    monkeypatch.setattr(
        prepare_product, "build_bitable_client", lambda **_: object()
    )
    monkeypatch.setattr(
        prepare_product, "DoudianFeishuLoader", lambda **_: FakeLoader()
    )
    monkeypatch.setattr(
        prepare_product,
        "shape_task_params_from_record",
        lambda record: {**shaped, "记录id": "mock-record"},
    )

    out = prepare_product.run(
        {"platform": platform, "source": {"record_id": "mock-record"}}
    )
    assert out["ok"] is True
    assert out["task_param"]["规格模板_list"]["大卷"]["价格"] == 19.9
    assert out["task_param"]["上架属性"]["是否有护翼"] == "否"
    assert out["task_param"]["素材主图"]


def test_prepare_tmall_missing_config_keeps_message(monkeypatch):
    monkeypatch.setattr(prepare_product, "load_envs", lambda *a, **k: None)
    monkeypatch.delenv("TMALL_FEISHU_APP_TOKEN", raising=False)
    monkeypatch.delenv("TMALL_FEISHU_PRODUCT_TABLE", raising=False)
    monkeypatch.delenv("DOUDIAN_FEISHU_APP_TOKEN", raising=False)
    monkeypatch.delenv("DOUDIAN_FEISHU_PRODUCT_TABLE", raising=False)
    out = prepare_product.run(
        {"platform": "tmall", "source": {"record_id": "mock-record"}}
    )
    assert out["ok"] is False
    assert "缺少天猫飞书商品表配置" in out["error"]


def test_prepare_tmall_requires_spec_table(monkeypatch):
    monkeypatch.setattr(prepare_product, "load_envs", lambda *a, **k: None)
    monkeypatch.setenv("TMALL_FEISHU_APP_TOKEN", "mock-app")
    monkeypatch.setenv("TMALL_FEISHU_PRODUCT_TABLE", "mock-table")
    monkeypatch.delenv("TMALL_FEISHU_SPEC_TABLE", raising=False)
    monkeypatch.delenv("DOUDIAN_FEISHU_SPEC_TABLE", raising=False)
    out = prepare_product.run(
        {"platform": "tmall", "source": {"record_id": "mock-record"}}
    )
    assert out["ok"] is False
    assert "规格表" in out["error"]
