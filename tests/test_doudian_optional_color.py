"""用模拟的抖店类目表单核对颜色留空、必填保护以及最终提交包的 SKU 关联。"""

# json 读取预演生成的提交包，避免只测中间变量，遗漏最后一步的属性回填。
import json
# struct.pack 构造正方形 PNG 文件头，供真实的本地尺寸校验读取。
from struct import pack
# Mock 隔离抖店网络请求，测试不需要登录或发布商品。
from unittest.mock import Mock

# pytest 分别覆盖单款、多个包装规格以及类目禁止自定义的情况。
import pytest

from doudian.publish import pipeline


@pytest.mark.parametrize("names", [("洗护瓶",), ("1盒", "2盒", "3盒【推荐】", "6盒【常备】")])
def test_optional_color_omitted_without_losing_skus(tmp_path, monkeypatch, names):
    # 整个“商品规格”必填并不表示“颜色分类”必填。保留真实的规格图查找和组包过程。
    spec = {"required": True, "label": "商品规格", "value": [],
            "items": [{"label": "颜色分类", "required": False}],
            "additions": {"support_diy": True, "all_spec_pic_required": True, "spec_item_len_limit": 2}}
    props = {
        "items": [
            {"id": "10", "label": "颜色", "required": False},
            {"id": "11", "label": "颜色分类", "required": False,
             "value": [{"value_name": "预填颜色", "value_id": "7"}]},
            {"id": "12", "label": "材质", "required": False},
        ],
        "value": {"10": [{"value_id": "1", "value_name": "白色"}],
                  "12": [{"value_id": "2", "value_name": "棉"}]},
    }
    pub = Mock()
    pub.get_schema.return_value = {"data": {"context": {"category_id": "22"},
                                           "model": {"spec_detail": spec, "category_properties": props}}}
    pub.get_freight_template_list.return_value = {"data": []}
    monkeypatch.setattr(pipeline, "ProductPublisher", Mock(return_value=pub))
    monkeypatch.setattr(pipeline, "_select_publish_category", Mock(return_value=({"category_leaf_id": 22}, False)))
    for hook in ("_soft_recommend_title", "_soft_ai_recommend_category", "_soft_image_checks",
                 "_soft_title_badword", "simulate_manual_prefetch"):
        monkeypatch.setattr(pipeline, hook, Mock())
    monkeypatch.setattr(pipeline, "sleep_after_uploads", Mock(return_value=0))
    monkeypatch.setattr(pipeline, "_upload_paths", lambda pub, paths, *a, **kw: [
        f"https://example.invalid/{path.name}" for path in paths
    ])
    for key, stems in (("pc", ("1", "2", "3")), ("spec", names)):
        folder = tmp_path / pipeline.DEFAULT_FOLDERS[key]
        folder.mkdir()
        for stem in stems:
            (folder / f"{stem}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + pack(">I4sII", 13, b"IHDR", 800, 800))
    product = {
        "链接长标题": "测试商品", "freight_id": 1, "规格参数名": ["颜色分类"],
        "规格模板_list": {name: {"规格参数1-名称": "颜色分类", "价格": i + 0.5,
                                "现货库存": i + 10, "聚水潭_编码": f"sku-{i}"} for i, name in enumerate(names)},
        "上架属性": {"颜色": "红色"},
        "category_properties": {"10": [{"value_id": "0", "value_name": "蓝色"}]},
    }
    if len(names) > 1:
        # 护垫任务只有规格组沿用了飞书的“颜色分类”，普通商品属性里没有颜色字段。
        props["items"] = [props["items"][-1]]
        props["value"].pop("10")
        product.pop("category_properties")
        product["上架属性"] = {"材质": ["棉"]}
    report = pipeline.publish_product(product, client=Mock(), asset_dir=tmp_path, report_dir=tmp_path,
                                      do_submit=False, include_sku_pic=True)
    pub.add_with_schema.assert_not_called()
    assert not report["block"], report["block"]
    assert report["properties_blank"] == []
    model = json.loads((tmp_path / "publish_model_yingdao.json").read_text(encoding="utf-8"))
    assert set(model["category_properties"]["value"]) == {"12"}
    groups = [group for group in model["spec_detail"]["value"] if not group.get("is_default")]
    assert [group["name"] for group in groups] == ["规格"]
    rows = model["sku_detail"]["value"]
    for i, (name, value, row) in enumerate(zip(names, groups[0]["spec_values"], rows, strict=True)):
        assert value["name"] == name
        assert value["img_url"] == f"https://example.invalid/{name}.png"
        assert row["spec_detail_ids"] == [value["id"]]
        assert row["sku_pic"] == [value["img_url"]]
        assert (row["code"], row["price"], row["stock_info"]["stock_num"]) == (f"sku-{i}", str(i + 0.5), i + 10)
    assert product["规格参数名"] == ["颜色分类"]


@pytest.mark.parametrize("field", [
    {"additions": {"support_diy": False}}, {},
    {"disabled": True, "additions": {"support_diy": True}},
    {"available": False, "additions": {"support_diy": True}},
])
def test_color_spec_needs_permission_for_custom_group(field):
    schema = {"data": {"model": {"spec_detail": field}}}
    with pytest.raises(ValueError, match="颜色分类"):
        pipeline._check_category_specs(schema, "颜色分类", ["洗护瓶"], {})


@pytest.mark.parametrize("source,key", [("items", "label"), ("value", "name")])
def test_required_color_group_cannot_be_replaced(source, key):
    spec = {"additions": {"support_diy": True}, source: [{key: "颜色分类", "required": True}]}
    with pytest.raises(ValueError, match="必填.*颜色分类.*标准"):
        pipeline._check_category_specs({"data": {"model": {"spec_detail": spec}}}, "颜色分类", ["一盒"], {})


def test_required_color_property_and_other_spec_names_are_preserved():
    color = {"id": "10", "label": "颜色", "required": True,
             "options": [{"value_id": "7", "value_name": "白色"}]}
    schema = {"data": {"model": {"category_properties": {"items": [color]}}}}
    assert pipeline._resolve_publish_properties(schema, {})[1] == ["必填属性「颜色」缺少可提交的值"]
    props, errors = pipeline._resolve_publish_properties(schema, {"上架属性": {"颜色": "白色"}})
    assert not errors and props["10"] == color["options"]
    assert pipeline._check_category_specs(schema, "包装数量", ["一盒"], {}) == "包装数量"


def test_only_skip_explicit_optional_colors_in_appeal_form():
    # 未说明必填性的字段保留原有处理。近似名称不能因为含“颜色”二字一起被过滤。
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "10", "label": "颜色", "required": False},
        {"id": "11", "label": "颜色分类"},
        {"id": "12", "label": "灯光颜色", "required": False},
    ]}}}}
    product = {"上架属性": {"颜色": "白色", "颜色分类": "红色", "灯光颜色": "黄色"}}
    props = pipeline._appeal_properties(Mock(), None, schema, product, 22)
    assert set(props) == {"11", "12"}


def test_generic_spec_still_checks_images():
    schema = {"data": {"model": {"spec_detail": {"additions": {
        "support_diy": True, "all_spec_pic_required": True,
    }}}}}
    with pytest.raises(ValueError, match="规格图.*两盒"):
        pipeline._check_category_specs(schema, "颜色", ["一盒", "两盒"], {"一盒"})
