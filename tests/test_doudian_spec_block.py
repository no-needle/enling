"""离线验证规格图错误在上传之前终止，并回写对应飞书记录。"""

# Mock 替代飞书、浏览器和发布接口，测试不触发真实上架。
from unittest.mock import Mock

# pytest 覆盖全部和部分规格缺图两种情况。
import pytest

from doudian.publish import auto


@pytest.mark.parametrize("first", ["牙刷2只", "牙刷2支"])
def test_bad_spec_stops_and_writes_remark(tmp_path, monkeypatch, first):
    folder = tmp_path / "规格图"
    folder.mkdir()
    for name in (first, "牙刷2只+牙膏1支"):
        (folder / f"{name}.jpg").touch()
    loader = Mock()
    monkeypatch.setattr(auto, "_verify_publish_shop", Mock())
    monkeypatch.setattr(auto, "prepare_product_assets", Mock(return_value=tmp_path))
    monkeypatch.setattr(auto, "publish_product", Mock())
    monkeypatch.setattr(auto, "write_one_published_to_db", Mock())
    monkeypatch.setattr(auto.DoudianBrowserRiskSession, "from_page", Mock(side_effect=AssertionError))
    report = auto.publish_from_task_params(
        {"记录id": "recTest", "上架属性": {"品牌": "测试"}, "shop": "测试店",
         "规格模板_list": {"牙刷2支": {}, "牙刷2支+牙膏1支": {}}},
        browser=Mock(), loader=loader, do_submit=True, update_feishu=True,
    )
    reason = report["block"][0]
    assert "牙刷2支+牙膏1支" in reason and "牙刷2只+牙膏1支.jpg" in reason
    loader.update_publish_status.assert_called_once_with("recTest", status="数据异常", remark=reason)
    auto.publish_product.assert_not_called()
    auto.write_one_published_to_db.assert_not_called()


def test_allow_no_images_or_complete_match(tmp_path):
    product = {"规格模板_list": {"牙刷2支": {}, "停用款": {"是否上架": "否"}}}
    assert not auto._spec_binding_error(product, tmp_path)
    folder = tmp_path / "规格图"
    folder.mkdir()
    (folder / "牙刷2支.jpg").touch()
    assert not auto._spec_binding_error(product, tmp_path)
    # 规范化会忽略空格，但不同 SKU 不应因此共用同一个文件。
    product["规格模板_list"]["牙刷 2支"] = {}
    assert "重复绑定" in auto._spec_binding_error(product, tmp_path)


def test_ambiguous_normalized_names_are_blocked(tmp_path):
    folder = tmp_path / "规格图"
    folder.mkdir()
    for name in ("牙刷2支", "牙刷 2支"):
        (folder / f"{name}.jpg").touch()
    reason = auto._spec_binding_error({"规格模板_list": {"牙刷 2 支": {}}}, tmp_path)
    assert "多个" in reason and "牙刷2支.jpg" in reason and "牙刷 2支.jpg" in reason
    assert not auto._spec_binding_error({"规格模板_list": {"牙刷2支": {}}}, tmp_path)
