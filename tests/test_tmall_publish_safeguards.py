"""验证正式上架前的店铺确认、运费模板和详情图参数。"""

import pytest  # pytest 参数化覆盖发布前的拒绝条件。

from apps.tmall_publish import (
    AutoPublishError,
    _apply_publish_freight,
    _publish_detail_paths,
    _verify_publish_shop,
)


@pytest.mark.parametrize("actual", ["其他店铺", ""])
def test_shop_mismatch_or_absent_blocks_submission(monkeypatch, actual):
    monkeypatch.delenv("TMALL_SHOP_INFO_PATH", raising=False)
    with pytest.raises(AutoPublishError):
        _verify_publish_shop(None, {"models": {"global": {"shopName": actual}}}, "目标店铺")


def test_shop_matches_authenticated_info_endpoint(monkeypatch):
    # SimpleNamespace 模拟 HTTP 响应，只提供任务需要的店铺信息字段。
    from types import SimpleNamespace

    monkeypatch.setenv("TMALL_SHOP_INFO_PATH", "/mock/shop")
    def get(path):
        assert path == "/mock/shop"
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": {"shopName": "目标店铺"}})

    _verify_publish_shop(SimpleNamespace(get=get), {}, "目标店铺")


def test_freight_uses_matching_shop_option():
    schema = {
        "models": {"tmExtractWay": {"props": {"options": [{"text": "免邮", "value": "22"}]}}},
        "form_values": {"tmExtractWay": {"value": ["2"], "logistics": {"buyer": {"template": {"value": "11"}}}}},
    }
    form = {}
    _apply_publish_freight(form, schema, template_name="免邮", template_id="")
    assert form["tmExtractWay"]["logistics"]["buyer"]["template"]["value"] == "22"
    assert schema["form_values"]["tmExtractWay"]["logistics"]["buyer"]["template"]["value"] == "11"
    with pytest.raises(AutoPublishError):
        _apply_publish_freight({}, schema, template_name="未知模板", template_id="")


def test_details_are_separate_from_main_image():
    assert _publish_detail_paths(
        {"detail_image_paths": ["detail-1.jpg", "detail-2.jpg"]}, {}, None, download_media=False,
    ) == ["detail-1.jpg", "detail-2.jpg"]


def test_missing_schema_required_attribute_is_reported():
    from apps.tmall_publish import _check_required_publish_attrs

    schema = {"itemProp": [{"id": "p-123", "label": "材质", "required": True}]}
    with pytest.raises(AutoPublishError, match="材质"):
        _check_required_publish_attrs(schema, {"itemProp": {}})
    _check_required_publish_attrs(schema, {"itemProp": {"p-123": {"value": "1"}}})


def test_media_ratio_checks_pixels(monkeypatch):
    # 用内存图像模拟解码，比例检查不依赖真实素材。
    import cv2
    import numpy as np

    from apps.tmall_publish import _validate_publish_image_ratio

    monkeypatch.setattr(np, "fromfile", lambda *args, **kwargs: np.array([1], dtype=np.uint8))
    monkeypatch.setattr(cv2, "imdecode", lambda *args: np.zeros((800, 600, 3), dtype=np.uint8))
    _validate_publish_image_ratio(["mobile.png"], width_ratio=3, height_ratio=4, label="手机主图")
    with pytest.raises(AutoPublishError, match="需要 1:1"):
        _validate_publish_image_ratio(["main.png"], width_ratio=1, height_ratio=1, label="电脑主图")


def test_natural_image_order_and_empty_enum_value():
    # Path 只构造文件名，无需创建真实素材。
    from pathlib import Path

    from apps.tmall_publish import _check_required_publish_attrs, _image_order

    files = [Path("10.jpg"), Path("2.jpg"), Path("01.jpg")]
    assert [path.name for path in sorted(files, key=_image_order)] == ["01.jpg", "2.jpg", "10.jpg"]
    schema = {"itemProp": [{"id": "p-123", "label": "材质", "required": True}]}
    with pytest.raises(AutoPublishError, match="材质"):
        _check_required_publish_attrs(schema, {"itemProp": {"p-123": {"value": ""}}})


@pytest.mark.parametrize("reject_status", [False, True])
def test_pending_verification_updates_feishu(monkeypatch, reject_status):
    # SimpleNamespace 拼装飞书客户端替身，用于核对状态和备注的写入参数。
    from types import SimpleNamespace

    from apps.tmall_publish import _write_pending_verification
    from tmall.publish import feishu_writeback

    updates = []

    def write_status(record_id, **fields):
        updates.append((record_id, fields))
        if reject_status:
            raise ValueError("选项不存在")

    loader = SimpleNamespace(
        update_publish_status=write_status,
        client=SimpleNamespace(update_record=lambda *args: updates.append(args)),
        app_token="mock-app", product_table="mock-table",
    )
    monkeypatch.setattr(feishu_writeback, "build_tmall_feishu_loader", lambda: loader)
    result = _write_pending_verification("rec-test")
    assert result["ok"]
    assert updates[0][1]["status"] == "已提交待核验"
    assert "product_id" not in updates[0][1]
    if reject_status:
        assert "勿直接重发" in updates[1][3]["备注"]
