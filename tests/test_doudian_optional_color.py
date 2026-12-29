"""用模拟的抖店类目表单核对颜色留空、必填保护以及最终提交包的 SKU 关联。"""

# json 读取预演生成的提交包，避免只测中间变量，遗漏最后一步的属性回填。
import json
# struct.pack 构造正方形 PNG 文件头，供真实的本地尺寸校验读取。
from struct import pack
# Mock 隔离抖店网络请求，测试不需要登录或发布商品。
from unittest.mock import Mock

# pytest 分别覆盖单款、多个包装规格以及类目禁止自定义的情况。
import pytest

from applications.doudian_publish.src import pipeline


def test_publish_images_in_order_without_interval(tmp_path, monkeypatch):
    """即使机器保留旧间隔配置，发布流程也应在回调完成后直接发送下一张。"""
    from doudian.publish import product

    monkeypatch.setenv("DOUDIAN_UPLOAD_INTERVAL_MIN_SEC", "3")
    monkeypatch.setenv("DOUDIAN_UPLOAD_INTERVAL_MAX_SEC", "6")
    sleep = Mock()
    monkeypatch.setattr(product.time, "sleep", sleep)
    client = Mock()
    events = []

    def upload(path, *, data, files):
        assert len(files) == 1
        name = files[0][1][0]
        events.append(name)
        response = Mock(content=b"json")
        response.json.return_value = {"code": 0, "data": [name]}
        return response

    client.post.side_effect = upload
    paths = [tmp_path / name for name in ("2.jpg", "1.jpg")]
    for path in paths:
        path.write_bytes(b"image")
    urls = pipeline._upload_paths(pipeline.ProductPublisher(client), paths, "主图",
                                  on_each=lambda url, done: events.append(done))
    assert events == ["2.jpg", ["2.jpg"], "1.jpg", ["2.jpg", "1.jpg"]]
    assert urls == ["2.jpg", "1.jpg"]
    sleep.assert_not_called()


def test_toothbrush_shared_pack():
    """手动包把套餐名与包装计量分成两组，两个 SKU 共用同一包装值。"""
    names = ["万毛牙刷2支", "万毛牙刷2支+牙膏1支"]
    rule = {"name": "商品规格", "cp_id": 5116}
    field = {"items": [{"required": True, "additions": rule}]}
    body = {"data": {"context": {"category_id": "1000003604"}, "model": {"spec_detail": field}}}
    images = {name: f"https://example.org/{i}.jpg" for i, name in enumerate(names)}
    plan = pipeline._check_category_specs(body, "规格", names, images)
    groups, ids = pipeline._build_publish_specs(plan, [{"name": n} for n in names], images)
    assert [g["name"] for g in groups] == ["规格", "商品规格"]
    pack, = groups[1]["spec_values"]
    assert pack["name"] == "1支*1板" and pack["measure_info"]["template_id"] == 607
    assert [p["unit_name"] for p in pack["measure_info"]["values"]] == ["支", "板"]
    for n, item, pair in zip(names, groups[0]["spec_values"], ids, strict=True):
        assert item["img_url"] == images[n] and pair == [item["id"], pack["id"]]
    body["data"]["context"]["category_id"] = "123"
    with pytest.raises(ValueError, match="必填销售规格"):
        pipeline._check_category_specs(body, "规格", names, images)
    body["data"]["context"]["category_id"] = "1000003604"
    rule["measure_templates"] = [{"template_id": 607, "disabled": True}]
    with pytest.raises(ValueError, match="计量模板"):
        pipeline._check_category_specs(body, "规格", names, images)


def test_belly_band_shared_size():
    """护脐带只有包装组合不同，五个 SKU 应引用同一个均码且保留各自的图和编码。"""
    names = ["纱布护脐带1盒" + suffix for suffix in
             ("", "+碘伏棉签1盒", "+防水贴1盒", "+防水贴1盒+碘伏棉签1盒", "+防水贴2盒")]
    images = {name: f"https://example.com/{i}.jpg" for i, name in enumerate(names)}
    skus = [{"name": name, "price": 23.9 + i, "stock": 100, "code": str(i)} for i, name in enumerate(names)]
    size = {"name": "尺码大小", "cp_id": 22, "property_values": [{"value": "均码", "cpv_id": 88}]}
    field = {"items": [{"additions": {"name": "颜色分类", "cp_id": 11, "support_diy": True}},
                       {"required": True, "additions": size}]}
    body = {"data": {"context": {"category_id": "1000009587"}, "model": {"spec_detail": field}}}
    plan = pipeline._check_category_specs(body, "颜色分类", names, images)
    groups, ids = pipeline._build_publish_specs(plan, skus, images)
    rows = pipeline._build_publish_sku_rows(skus, ids, {})
    assert [g["name"] for g in groups] == ["颜色分类", "尺码大小"]
    shared, = groups[1]["spec_values"]
    assert shared["name"] == "均码" and shared["cpv_id"] == 88
    assert len(set(v["id"] for v in groups[0]["spec_values"]) | {shared["id"]}) == 6
    for i, (row, value) in enumerate(zip(rows, groups[0]["spec_values"], strict=True)):
        assert row["spec_detail_ids"] == [value["id"], shared["id"]]
        assert row["code"] == str(i) and value["img_url"] == images[names[i]]
    with pytest.raises(ValueError, match="尺码大小"):
        pipeline._check_category_specs(body, "颜色分类", ["纱布护脐带1盒+大码"], {})
    size["property_values"] = []
    with pytest.raises(ValueError, match="均码"):
        pipeline._check_category_specs(body, "颜色分类", names, images)
    body["data"]["context"]["category_id"] = "其他类目"
    with pytest.raises(ValueError, match="必填销售规格"):
        pipeline._check_category_specs(body, "颜色分类", names, images)


def test_belly_band_template(tmp_path, monkeypatch):
    """模板 ID 用字符串保留精度，且不把旧商品或别的店铺的信息写进本次请求。"""
    pub = Mock()
    pub._common_body_fields.return_value = {"appid": 1}
    pub.batch_upload_images.return_value = {"urls": ["https://example.com/new.jpg"]}
    post = Mock(return_value={"code": 0, "data": {"template_id": "9876543210123456789"}})
    monkeypatch.setattr(pipeline, "signed_json_post", post)
    monkeypatch.setattr(pipeline, "query_params_without_sign", lambda _: {})
    ctx = {"shop_id": "12", "category_id": "1000009587", "product_id": "0", "feature": {}}
    js = Mock(return_value="/9j/2Q==")
    args = (pub, js, ctx, tmp_path, [{"price": 23.9}], ["https://example.com/detail.jpg"])
    assert pipeline._create_band_template(*args) == "9876543210123456789"
    _, path, payload, _ = post.call_args.args
    assert path == "/product/tproduct/addTemplate"
    assert payload["context"]["feature"]["min_sku_price"] == "2390" and ctx["feature"] == {}
    assert payload["context"]["product_id"] == "0"
    assert json.loads(payload["component_data"])["config"]["均码"] == {"身高(cm)": "50", "体重(斤)": "4"}
    assert payload["image"]["url"] == "https://example.com/new.jpg"
    post.return_value = {"code": 0, "data": {}}
    with pytest.raises(ValueError, match="模板编号"):
        pipeline._create_band_template(*args)


def test_metered_pad_uses_allowed_color_category(monkeypatch):
    """成功包用其他孕产用品的颜色组，四个包装不能当成套餐计量文本提交。"""
    names = ["计量型1包", "计量型2包", "计量型3包", "计量型2包+产褥垫"]
    product = {"销售产品": "计量型卫生巾", "规格模版名称": "计量型卫生巾_抖音_规格_20261012021"}
    original = {"category_leaf_id": 123, "third_cname": "安睡裤/安心裤"}
    row = {"first_cid": 1000005784, "second_cid": 1000005794, "third_cid": 1000005950}
    data = {"candidate_category_details": [original, row]}
    tree = {0: (1000005784, "母婴用品"), 1000005784: (1000005794, "孕产妇用品"),
            1000005794: (1000005950, "其他孕产用品")}
    def children(client, parent):
        cid, label = tree[parent]
        return [{"id": cid, "name": label, "enable": True, "is_leaf": cid == 1000005950}]
    monkeypatch.setattr(pipeline, "list_category_children", children)
    select = pipeline._select_publish_category
    assert select(None, data, original, product=product)[0]["category_leaf_id"] == 1000005950
    assert select(None, data, original, product={}) == (original, False)
    field = {"items": [{"additions": {"name": "颜色分类", "cp_id": 2752, "support_diy": True}}]}
    plan = pipeline._check_category_specs({"data": {"model": {"spec_detail": field}}}, "颜色分类", names, {})
    groups, ids = pipeline._build_publish_specs(plan, [{"name": n} for n in names], {})
    assert groups[0]["cp_id"] == 2752 and groups[1]["is_default"]
    assert [v["name"] for v in groups[0]["spec_values"]] == names
    assert len(set(ids)) == 4
    row["status"] = 2
    with pytest.raises(ValueError, match="其他孕产用品"):
        select(None, data, original, product=product)


def _package_spec():
    """按安睡裤类目切换后的 getSchema 构造两项可选规格，调换顺序以排除按位置取值。"""
    return {
        "required": True, "label": "商品规格", "additions": {"support_default": True},
        "items": [
            {"required": False, "additions": {"name": "净含量", "cp_id": 3299, "support_diy": True}},
            {"required": False, "additions": {"name": "套餐类型", "cp_id": 3164, "support_diy": True,
                                               "ui_type": "measure"}},
        ],
        "value": [{"name": "套餐类型", "cp_id": 3164, "spec_values": []},
                  {"name": "净含量", "cp_id": 3299, "spec_values": []}],
    }


def _optional_size_spec():
    """披肩表单只推荐尺码，新增规格组和给尺码新增选项各有独立的权限。"""
    return {
        "required": True, "label": "商品规格",
        "additions": {"support_diy": True, "support_default": True, "all_spec_pic_required": True},
        "items": [{"id": "10000", "required": False, "additions": {
            "name": "尺码", "cp_id": 2989, "is_recommend": True, "support_diy": True,
        }}],
        "value": [{"id": "10000", "name": "尺码", "cp_id": 2989, "spec_values": []}],
    }


def test_custom_group_respects_required_size_and_image_rules():
    spec = _optional_size_spec()
    schema = {"data": {"model": {"spec_detail": spec}}}
    # 飞书也可能用“花型”等自由组名。权限取自规格组件，和单项是否支持自定义值无关。
    spec["items"][0]["additions"]["support_diy"] = False
    plan = pipeline._check_category_specs(schema, "花型", ["条纹"], {"条纹"})
    assert plan.name == "花型" and plan.cp_id is None
    with pytest.raises(ValueError, match="规格图.*米色条纹"):
        pipeline._check_category_specs(schema, "颜色分类", ["黑色条纹", "米色条纹"], {"黑色条纹"})
    spec["items"][0]["required"] = True
    with pytest.raises(ValueError, match="必填销售规格「尺码」"):
        pipeline._check_category_specs(schema, "颜色分类", ["灰色条纹"], {"灰色条纹"})


@pytest.mark.parametrize("permission,disable_add", [(False, False), (None, False), ("false", False), (True, True)])
def test_optional_size_cannot_grant_permission_for_a_new_group(permission, disable_add):
    spec = _optional_size_spec()
    spec["additions"].update(support_diy=permission, disable_add=disable_add)
    schema = {"data": {"model": {"spec_detail": spec}}}
    with pytest.raises(ValueError, match="没有销售规格.*颜色分类.*尺码"):
        pipeline._check_category_specs(schema, "颜色分类", ["灰色条纹"], {"灰色条纹"})


@pytest.mark.parametrize("support_default", [True, False])
def test_custom_group_ids_and_default_follow_schema(monkeypatch, support_default):
    # 固定生成器，复现批量组包时临时编号碰撞，确认每个 SKU 始终指向自己的规格值。
    monkeypatch.setattr("doudian.publish.product._frontend_spec_id", lambda: "1000000")
    spec = _optional_size_spec()
    spec["additions"]["support_default"] = support_default
    schema = {"data": {"model": {"spec_detail": spec}}}
    names = ["灰色条纹", "黑色条纹", "米色条纹"]
    skus = [{"name": name, "price": 38.0} for name in names]
    images = {name: f"https://example.invalid/{name}.jpg" for name in names}
    plan = pipeline._check_category_specs(schema, "颜色分类", names, images)
    groups, ids = pipeline._build_publish_specs(plan, skus, images)
    assert len(groups) == (2 if support_default else 1)
    all_ids = [group["id"] for group in groups]
    all_ids.extend(value["id"] for group in groups for value in group["spec_values"])
    assert len(all_ids) == len(set(all_ids))
    assert ids == [value["id"] for value in groups[0]["spec_values"]]
    rows = pipeline._build_publish_sku_rows(skus, ids, {})
    assert [row["price"] for row in rows] == ["38"] * 3


def _measured_package():
    """保留抓包中单品模板的三段结构，单位从对应模块选择。"""
    spec = _package_spec()
    group = spec["items"][1]
    group["id"] = "10000"
    group["additions"]["measure_templates"] = [{
        "display_name": "单品", "template_id": 80, "value_modules": [
            {"module_id": 96, "unit_options": []},
            {"module_id": 97, "suffix": "*", "unit_options": [{"label": "片", "value": 112}]},
            {"module_id": 98, "unit_options": [{"label": "盒", "value": 117}],
             "validate_rule": {"min": 1, "max": 10000}},
        ],
    }]
    return spec


def test_wet_paper_package_matches_manual_submission():
    """飞书的提数与商品简称中的包数相符时，保留原名绑图并生成结构化包装。"""
    names = [f"100片{i}提" for i in (1, 2, 3)]
    product = {"上架属性": {"抽数": "100抽"}, "规格模板_list": {
        name: {"聚水潭_商品简称": f"【湿厕纸*{i}包】"} for i, name in enumerate(names, 1)}}
    group = {"required": True, "id": "10000", "additions": {"name": "包装规格", "cp_id": 1870}}
    body = {"data": {"context": {"category_id": "1000004735"}, "model": {"spec_detail": {"items": [group]}}}}
    images = {name: f"https://example.org/{i}.jpg" for i, name in enumerate(names)}
    plan = pipeline._check_category_specs(body, "颜色分类", names, images, product=product)
    groups, ids = pipeline._build_publish_specs(plan, [{"name": n} for n in names], images)
    assert len(groups) == 1 and groups[0]["name"] == "包装规格"
    for i, value in enumerate(groups[0]["spec_values"], 1):
        assert value["name"] == f"100片{i}提100抽*{i}包"
        assert value["img_url"] == images[names[i-1]] and value["id"] == ids[i-1]
        assert value["measure_info"]["template_id"] == 83
    product["规格模板_list"][names[0]]["聚水潭_商品简称"] = "【湿厕纸*2包】"
    with pytest.raises(ValueError, match="包数"):
        pipeline._check_category_specs(body, "颜色分类", names, images, product=product)


def test_pad_requires_one_measured_group_and_allows_missing_sku_images():
    """护垫两次 getSchema 都禁止新增规格组，允许在既有套餐类型下添加计量值。"""
    group = _measured_package()["items"][1]
    group["required"] = True
    group["additions"]["measure_templates"].insert(0, {"display_name": "两类组合", "template_id": 81})
    spec = {
        "required": True, "label": "商品规格", "items": [group],
        "additions": {"disable_add": True, "all_spec_pic_required": False, "expand_spec_pic": False},
        "value": [{"cp_id": 3164, "id": "10000", "name": "套餐类型", "spec_values": []}],
    }
    schema = {"data": {"model": {"spec_detail": spec}}}
    counts = (1, 2, 3, 6)
    names = [f"产妇护垫_20片_{n}盒" for n in counts]
    skus = [{"name": name, "price": price, "stock": 10000, "code": f"pad-{n}"}
            for n, name, price in zip(counts, names, (15.9, 29.9, 39.9, 78.9), strict=True)]
    plan = pipeline._check_category_specs(schema, "颜色分类", names, set())
    groups, ids = pipeline._build_publish_specs(plan, skus, {})
    rows = pipeline._build_publish_sku_rows(skus, ids, {})
    assert len(groups) == 1 and len(set(ids)) == 4
    assert (groups[0]["name"], groups[0]["cp_id"], groups[0]["id"]) == ("套餐类型", 3164, "10000")
    for n, sku, value, row in zip(counts, skus, groups[0]["spec_values"], rows, strict=True):
        assert set(value) == {"id", "name", "invalid", "measure_info"}
        assert value["name"] == f"产妇护垫20片*{n}盒"
        assert value["measure_info"]["template_id"] == 80
        assert row["spec_detail_ids"] == [value["id"]] and "sku_pic" not in row
        assert (row["code"], row["price"], row["stock_info"]["stock_num"]) == (
            sku["code"], str(sku["price"]), sku["stock"])
    # 单位无法匹配时不能把整条编码当作自定义商品名，绕开单品模板的校验。
    with pytest.raises(ValueError, match="单位「张」"):
        pipeline._check_category_specs(schema, "颜色分类", ["产妇护垫_20张_1盒"], set())


def test_measured_package_uses_live_template_and_unit_permissions():
    spec = _measured_package()
    schema = {"data": {"model": {"spec_detail": spec}}}
    group = spec["items"][1]
    template = group["additions"]["measure_templates"][0]
    template["template_id"] = 81
    unit = template["value_modules"][2]["unit_options"][0]
    unit["value"] = 987
    plan = pipeline._check_category_specs(schema, "颜色分类", ["护垫_20片_1盒"], set())
    info = plan.values[0]["measure_info"]
    assert info["template_id"] == 81 and info["values"][2]["unit_id"] == 987
    unit["available"] = False
    with pytest.raises(ValueError, match="单位「盒」"):
        pipeline._check_category_specs(schema, "颜色分类", ["护垫_20片_1盒"], set())
    group["additions"]["measure_templates"] = []
    with pytest.raises(ValueError, match="单品计量模板"):
        pipeline._check_category_specs(schema, "颜色分类", ["护垫_20片_1盒"], set())


@pytest.mark.parametrize("bad", ["护垫_20片_2袋", "护垫_20片_10001盒", "护垫_20片_0盒", "护垫2盒"])
def test_measured_package_rejects_invalid_or_mixed_rows(bad):
    schema = {"data": {"model": {"spec_detail": _measured_package()}}}
    with pytest.raises(ValueError, match="套餐类型"):
        pipeline._check_category_specs(schema, "颜色分类", ["护垫_20片_1盒", bad], set())


@pytest.mark.parametrize("names,expected_group", [
    (("洗护瓶",), "规格"),
    (("磨甲器基础款", "磨甲器护理套装"), "颜色分类"),
    (("灰色条纹", "黑色条纹", "米色条纹"), "颜色分类"),
    (tuple(f"产妇护垫_20片_{n}盒" for n in (1, 2, 3, 6)), "套餐类型"),
    (("1盒", "2盒", "3盒【推荐】", "6盒【常备】"), "规格"),
    (("计量型1包", "计量型2包", "计量型3包", "计量型2包+产褥垫"), "套餐类型"),
])
def test_optional_color_omitted_without_losing_skus(tmp_path, monkeypatch, names, expected_group):
    # 整个“商品规格”必填并不表示“颜色分类”必填。保留真实的规格图查找和组包过程。
    spec = _package_spec() if expected_group == "套餐类型" else {
        "required": True, "label": "商品规格", "value": [],
        "items": [{"label": "颜色分类", "required": False}],
        "additions": {"support_diy": True, "all_spec_pic_required": True, "spec_item_len_limit": 2},
    }
    measured = names[0].startswith("产妇护垫_")
    if measured:
        spec = _measured_package()
    if expected_group == "颜色分类":
        spec = _optional_size_spec()
    electric = names[0] == "磨甲器基础款"
    if electric:
        # 磨甲器只下发组件级权限，没有预定义销售规格。
        spec.pop("items")
        spec["value"] = []
    props = {
        "items": [
            {"id": "10", "label": "颜色", "required": False},
            {"id": "11", "label": "颜色分类", "required": False,
             "value": [{"value_name": "预填颜色", "value_id": "7"}]},
            # 两项都是选填。平台和旧任务的预填不能覆盖飞书的明确选择，也不能补回省略项。
            {"id": "13", "label": "是否为特殊用途化妆品", "required": False,
             "options": [{"value_name": "是", "value_id": "8"}],
             "value": [{"value_name": "是", "value_id": "8"}]},
            {"id": "14", "label": "是否为化妆品", "required": False,
             "options": [{"value_name": "是", "value_id": "9"}]},
            {"id": "12", "label": "材质", "required": False},
        ],
        "value": {"10": [{"value_id": "1", "value_name": "白色"}],
                  "14": [{"value_id": "7", "value_name": "否"}],
                  "12": [{"value_id": "2", "value_name": "棉"}]},
    }
    pub = Mock()
    pub.get_schema.return_value = {"data": {"context": {"category_id": "22"},
                                           "model": {"spec_detail": spec, "category_properties": props}}}
    pub.get_freight_template_list.return_value = {"data": []}
    if electric:
        fields = pub.get_schema.return_value["data"]["model"]
        fields["after_sale"] = {"value": {
            "three_guarantees": {"selected": True, "option_id": "1"},
            "fix_duration": {"selected": True, "option_id": "90"},
        }, "items": [{"id": k, "required": True} for k in ("three_guarantees", "fix_duration")]}
        fields["reduce_type"] = {"value": "1", "options": [{"value": "1"}, {"value": "2"}]}
    monkeypatch.setattr(pipeline, "ProductPublisher", Mock(return_value=pub))
    monkeypatch.setattr(pipeline, "_select_publish_category", Mock(return_value=({"category_leaf_id": 22}, False)))
    for hook in ("_soft_recommend_title", "_soft_ai_recommend_category", "_soft_image_checks",
                 "_soft_title_badword", "simulate_manual_prefetch"):
        monkeypatch.setattr(pipeline, hook, Mock())
    # 模拟正式提交，旧设备仍配置 40～60 秒时也不应调用传图后的等待。
    from doudian.publish import anti_risk
    wait = Mock(return_value=0)
    monkeypatch.setattr(anti_risk, "_sleep_range", wait)
    pub.add_with_schema.return_value = {"data": {"product_id": "123"}}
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
        "上架属性": {"颜色": "红色", "是否为化妆品": "是", "是否为特殊用途化妆品": "否"},
        "category_properties": {"10": [{"value_id": "0", "value_name": "蓝色"}],
                                "13": [{"value_id": "8", "value_name": "是"}]},
    }
    if len(names) > 1:
        # 护垫任务只有规格组沿用了飞书的“颜色分类”，普通商品属性里没有颜色字段。
        props["items"] = [props["items"][-1]]
        props["value"].pop("10")
        product.pop("category_properties")
        product["上架属性"] = {"材质": ["棉"]}
    report = pipeline.publish_product(product, client=Mock(), asset_dir=tmp_path, report_dir=tmp_path,
                                      do_submit=electric, include_sku_pic=True,
                                      anti_risk={"enabled": True, "post_upload_min_sec": 40, "post_upload_max_sec": 60})
    wait.assert_not_called()
    assert pub.add_with_schema.call_count == int(electric)
    assert not report["block"], report["block"]
    assert report["properties_blank"] == []
    model = json.loads((tmp_path / "publish_model_yingdao.json").read_text(encoding="utf-8"))
    properties = model["category_properties"]["value"]
    if electric:
        sale = model["after_sale"]["value"]
        assert sale["three_guarantees"] == {"selected": True, "option_id": "1"}
        assert sale["fix_duration"] == {"selected": True, "option_id": "90"}
        assert sale["supply_day_return_selector"]["option_id"] == "7-1"
        assert model["reduce_type"]["value"] == "2"

        # 复用相同素材跑一遍网页现签失败分支，确认默认占位组不会被当成第二维。
        monkeypatch.setattr(pipeline, "get_schema_via_browser", pub.get_schema)
        monkeypatch.setattr(pipeline, "get_freight_template_list_via_browser", pub.get_freight_template_list)

        def refuse(publisher, execute, **kwargs):
            execute("模拟提交")
            raise RuntimeError("非官方途径发品")

        monkeypatch.setattr(pipeline, "add_with_schema_via_browser", refuse)
        packet = {"status": 200, "text": json.dumps({"code": 10013, "msg": "非官方途径发品"})}
        blocked = pipeline.publish_product(product, client=Mock(), asset_dir=tmp_path, report_dir=tmp_path,
                                           do_submit=True, include_sku_pic=True, execute_js=lambda _: packet)
        assert blocked["risk_blocked"] and not blocked["_web_form"]["complex_spec"]
        assert [s["name"] for s in blocked["_web_form"]["skus"]] == list(names)
        # 处于降级状态时连首次接口创建都不能执行，表单仍要包含所有 SKU。
        submit = Mock(side_effect=AssertionError("降级后禁止调用创建接口"))
        monkeypatch.setattr(pipeline, "add_with_schema_via_browser", submit)
        web = pipeline.publish_product(product, client=Mock(), asset_dir=tmp_path, report_dir=tmp_path,
                                       do_submit=True, browser_submit=True, include_sku_pic=True,
                                       execute_js=lambda _: packet)
        submit.assert_not_called()
        assert not web["block"] and web["publish_mode"] == "browser"
        assert [s["name"] for s in web["_web_form"]["skus"]] == list(names)
    assert set(properties) == ({"12", "14"} if len(names) == 1 else {"12"})
    if len(names) == 1:
        assert properties["14"] == [{"value_id": "9", "value_name": "是"}]
    groups = [group for group in model["spec_detail"]["value"] if not group.get("is_default")]
    assert [group["name"] for group in groups] == [expected_group]
    if expected_group == "套餐类型":
        assert groups[0]["cp_id"] == 3164
    if expected_group == "颜色分类":
        # 影刀自由组保留默认占位，颜色不借用尺码的 cp_id，图片只挂在规格值上。
        assert set(groups[0]) == {"id", "name", "spec_values"}
        assert [g["name"] for g in model["spec_detail"]["value"]] == ["颜色分类", "默认"]
        assert len({v["id"] for v in groups[0]["spec_values"]}) == len(names)
    rows = model["sku_detail"]["value"]
    for i, (name, value, row) in enumerate(zip(names, groups[0]["spec_values"], rows, strict=True)):
        if measured:
            assert len(model["spec_detail"]["value"]) == 1
            assert groups[0]["id"] == "10000"
            assert value["name"] == name.replace("_20片_", "20片*")
            assert value["invalid"] is False
            assert value["measure_info"] == {"template_id": 80, "values": [
                {"module_id": 96, "prefix": "", "suffix": "", "value": "产妇护垫"},
                {"module_id": 97, "prefix": "", "suffix": "*", "value": "20", "unit_id": 112, "unit_name": "片"},
                {"module_id": 98, "prefix": "", "suffix": "", "value": str((1, 2, 3, 6)[i]),
                 "unit_id": 117, "unit_name": "盒"},
            ]}
            assert "cpv_id" not in value and "type_name" not in value
        else:
            assert value["name"] == name
        assert value["img_url"] == f"https://example.invalid/{name}.png"
        assert row["spec_detail_ids"] == [value["id"]]
        if expected_group == "颜色分类":
            assert set(value) == {"id", "name", "img_url"}
            assert "sku_pic" not in row
        elif expected_group == "套餐类型":
            if not measured:
                assert (value["cpv_id"], value["type_name"]) == (0, "自定义")
            assert "sku_pic" not in row
        else:
            assert row["sku_pic"] == [value["img_url"]]
        assert (row["code"], row["price"], row["stock_info"]["stock_num"]) == (f"sku-{i}", str(i + 0.5), i + 10)
    assert product["规格参数名"] == ["颜色分类"]


@pytest.mark.parametrize("name,values", [
    ("颜色分类", ["红色", "蓝色"]), ("颜色", ["1包", "蓝色"]), ("颜色分类", ["100ml"]),
    ("尺寸", ["1包", "2包"]), ("颜色分类", []),
])
def test_package_fallback_does_not_guess_unrelated_specs(name, values):
    schema = {"data": {"model": {"spec_detail": _package_spec()}}}
    with pytest.raises(ValueError, match="没有销售规格"):
        pipeline._check_category_specs(schema, name, values, set(values))


def test_package_fallback_respects_actual_group_permissions_and_required_fields():
    spec = _package_spec()
    schema = {"data": {"model": {"spec_detail": spec}}}
    net, package = spec["items"]
    package["additions"].update(cp_id=77, support_diy=False)
    with pytest.raises(ValueError, match="套餐类型.*未匹配标准值"):
        pipeline._check_category_specs(schema, "颜色分类", ["1包"], set())
    # 对于平台已经提供标准值的套餐，直接选用它的编号，即使不允许自定义也可提交。
    package["additions"]["property_values"] = [{"value": "1包", "cpv_id": 123}]
    plan = pipeline._check_category_specs(schema, "颜色", ["1包"], set())
    assert (plan.name, plan.cp_id, plan.values) == ("套餐类型", 77, ({"cpv_id": 123},))
    net["required"] = True
    with pytest.raises(ValueError, match="必填销售规格「净含量」"):
        pipeline._check_category_specs(schema, "颜色分类", ["1包"], set())
    net["required"] = False
    spec["additions"]["all_spec_pic_required"] = True
    with pytest.raises(ValueError, match="规格图.*1包"):
        pipeline._check_category_specs(schema, "颜色分类", ["1包"], set())
    package["disabled"] = True
    with pytest.raises(ValueError, match="套餐类型.*不可用"):
        pipeline._check_category_specs(schema, "颜色分类", ["1包"], {"1包"})
    # 旧表单 value 即使留着套餐占位，当前 items 只开放净含量时也不能把包装塞进去。
    spec["items"] = [net]
    with pytest.raises(ValueError, match="没有销售规格.*可选规格：净含量"):
        pipeline._check_category_specs(schema, "颜色分类", ["1包"], {"1包"})


def test_existing_color_alias_precedes_package_fallback():
    spec = _package_spec()
    spec["items"].append({"additions": {"name": "颜色", "cp_id": 88, "support_diy": True}})
    schema = {"data": {"model": {"spec_detail": spec}}}
    plan = pipeline._check_category_specs(schema, "颜色分类", ["1包"], set())
    assert (plan.name, plan.cp_id) == ("颜色", 88)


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


@pytest.mark.parametrize("whole", [True, False])
def test_required_season_prefill_before_validation(whole):
    """两种预填结构都要在必填检查前取值，不能覆盖飞书或接受已过期的选项。"""
    spring = {"value_name": "春", "value_id": "64321"}
    winter = {"value_name": "冬", "value_id": "64531"}
    season = {"id": "1343", "label": "适用季节", "required": True, "additions": {"ui_type": "multi_select"},
              "options": [spring, winter]}
    props = {"items": [season]}
    schema = {"data": {"model": {"category_properties": props}}}
    rows = [dict(spring)]
    if whole:
        props["value"] = {"1343": rows}
    else:
        season["value"] = rows
    result, errors = pipeline._resolve_publish_properties(schema, {"上架属性": {"适用季节": ""}})
    assert not errors and result["1343"][0]["value_id"] == "64321"
    result, errors = pipeline._resolve_publish_properties(schema, {"上架属性": {"适用季节": "冬"}})
    assert not errors and result["1343"][0]["value_id"] == "64531"
    rows[0]["value_id"] = "999"
    assert pipeline._resolve_publish_properties(schema, {})[1]
    rows.clear()
    assert pipeline._resolve_publish_properties(schema, {})[1]


def test_band_season_only_when_missing():
    """必填季节缺省时使用四季通用，平台预填和飞书明确选择均优先。"""
    season = {"id": "1343", "label": "适用季节", "required": True,
              "additions": {"ui_type": "multi_select", "diy_type": 1},
              "options": [{"value_name": "春", "value_id": "1"}, {"value_name": "四季通用", "value_id": "2"}]}
    schema = {"data": {"context": {"category_id": "1000009587"},
                       "model": {"category_properties": {"items": [season]}}}}
    product = {"销售产品": "婴儿护脐带", "规格模版名称": "婴儿护脐带_抖音_规格_20261014049"}
    props, errors = pipeline._resolve_publish_properties(schema, product)
    assert not errors and props["1343"][0]["value_id"] == "2"
    assert pipeline._resolve_publish_properties(schema, {})[0] == props
    season["value"] = [season["options"][0]]
    assert pipeline._resolve_publish_properties(schema, product)[0]["1343"][0]["value_name"] == "春"
    season["value"] = []
    season["options"].pop()
    assert pipeline._resolve_publish_properties(schema, product)[1]


def test_required_season_across_categories():
    """跨类目按在线选项补齐必填季节，不对选填项设置默认值。"""
    season = {"id": "1343", "label": "适用季节", "required": True,
              "additions": {"ui_type": "multi_select"},
              "options": [{"value_name": "春", "value_id": "1"}, {"value_name": "四季通用", "value_id": "99"}]}
    schema = {"data": {"context": {"category_id": "1000009661"},
                       "model": {"category_properties": {"items": [season]}}}}
    product = {"上架属性": {"适用季节": ""}}
    resolve = pipeline._resolve_publish_properties
    props, errors = resolve(schema, product)
    assert not errors and props["1343"][0]["value_id"] == "99"
    assert resolve(schema, dict(product, 上架属性={"适用季节": "春"}))[0]["1343"][0]["value_id"] == "1"
    schema["data"]["context"]["category_id"] = "123"
    assert resolve(schema, {})[0] == props
    season["required"] = False
    assert resolve(schema, {}) == ({}, [])
    season["required"] = True
    season["options"].pop()
    assert resolve(schema, product)[1]


def test_required_color_property_and_other_spec_names_are_preserved():
    color = {"id": "10", "label": "颜色", "required": True,
             "options": [{"value_id": "7", "value_name": "白色"}]}
    schema = {"data": {"model": {"category_properties": {"items": [color]}}}}
    assert pipeline._resolve_publish_properties(schema, {})[1] == ["必填属性「颜色」缺少可提交的值"]
    props, errors = pipeline._resolve_publish_properties(schema, {"上架属性": {"颜色": "白色"}})
    assert not errors and props["10"] == color["options"]
    assert pipeline._check_category_specs(schema, "包装数量", ["一盒"], {}).name == "包装数量"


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


def _sales_schema(*, diy=True, required=False):
    """脱敏还原切换后的表单。颜色组的临时 id 会变化，业务编号在子项 additions 内。"""
    color = {
        "id": "30000", "label": "", "required": required, "available": True, "disabled": False,
        "additions": {
            "cp_id": 2752, "name": "颜色分类", "support_diy": diy,
            "property_values": [
                {"value": "白色系", "cp_id": 4471, "cpv_id": 7054, "is_leaf": False,
                 "children": [{"value": "白色", "cp_id": 2752, "cpv_id": 35497, "is_leaf": True}]}
            ],
        },
    }
    field = {
        "required": True, "available": True, "label": "商品规格",
        "additions": {"all_spec_pic_required": True, "support_default": True},
        "items": [{"additions": {"name": "版本", "cp_id": 326, "support_diy": True}}, color],
        "value": [{"name": "颜色分类", "cp_id": 2752, "id": "30000", "spec_values": []}],
    }
    return {"data": {"model": {"spec_detail": field}}}


def test_color_leaf_precedes_custom_and_missing_pictures_still_block():
    schema = _sales_schema()
    names = ["洗护瓶", "白色"]
    plan = pipeline._check_category_specs(schema, "颜色分类", names, set(names))
    assert (plan.name, plan.cp_id) == ("颜色分类", 2752)
    assert plan.values[0] == {"type_name": "自定义", "cpv_id": 0}
    assert plan.values[1] == {"type_name": "白色系", "cpv_id": 35497}
    with pytest.raises(ValueError, match="规格图.*白色"):
        pipeline._check_category_specs(schema, "颜色分类", names, {"洗护瓶"})


def test_required_color_and_standard_only_group_obey_their_own_flags():
    schema = _sales_schema(diy=False, required=True)
    field = schema["data"]["model"]["spec_detail"]
    field["additions"]["support_diy"] = True
    plan = pipeline._check_category_specs(schema, "颜色分类", ["白色"], {"白色"})
    assert plan.values[0]["cpv_id"] == 35497
    for name in ("白色系", "洗护瓶"):
        with pytest.raises(ValueError, match="颜色分类.*标准"):
            pipeline._check_category_specs(schema, "颜色分类", [name], {name})
    with pytest.raises(ValueError, match="必填.*颜色分类"):
        pipeline._check_category_specs(schema, "版本", ["常规"], {"常规"})
    field["items"][1]["disabled"] = True
    with pytest.raises(ValueError, match="颜色分类"):
        pipeline._check_category_specs(schema, "颜色分类", ["白色"], {"白色"})


def test_standard_values_must_be_unambiguous_and_belong_to_current_group():
    schema = _sales_schema(diy=False)
    opts = schema["data"]["model"]["spec_detail"]["items"][1]["additions"]["property_values"]
    opts[0]["children"].append({"value": "白色", "cp_id": 2752, "cpv_id": 12, "is_leaf": True})
    with pytest.raises(ValueError, match="白色.*重名"):
        pipeline._check_category_specs(schema, "颜色分类", ["白色"], {"白色"})
    opts[0]["children"][1]["cp_id"] = 999
    assert pipeline._check_category_specs(schema, "颜色分类", ["白色"], {"白色"}).values[0]["cpv_id"] == 35497


@pytest.mark.parametrize("raw,expected", [
    (None, "否"), ("", "否"), ([], "否"), ("否", "否"), ("不是", "否"),
    (" 是 ", "是"), (["是"], "是"), ([{"text": "是"}], "是"), ({"text_arr": ["是"]}, "是"),
])
def test_cosmetic_defaults_to_no_unless_feishu_explicitly_says_yes(raw, expected):
    no = {"value_name": "否", "value_id": "7310"}
    yes = {"value_name": "是", "value_id": "23964"}
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "5943", "label": "是否为化妆品", "required": True, "options": [yes, no]},
        {"id": "1542", "label": "是否为特殊用途化妆品", "required": False, "options": [yes, no]},
    ]}}}}
    # 即使旧预填值与本次飞书选择相反，也只能按飞书重新匹配当前表单。
    product = {"上架属性": {"是否为特殊用途化妆品": "否"},
               "category_properties": {"5943": [yes if expected == "否" else no]}}
    if raw is not None:
        product["上架属性"]["是否为化妆品"] = raw
    before = json.dumps(product)
    result = {"5943": [yes if expected == "是" else no]}
    assert pipeline._appeal_properties(Mock(), None, schema, product, 22) == result
    assert pipeline._resolve_publish_properties(schema, product) == (result, [])
    assert json.dumps(product) == before


def test_cosmetic_default_follows_actual_schema_and_never_injects_unknown_fields():
    no = {"value_name": "否", "value_id": "77"}
    props = {"items": [{"id": "88", "label": "是否为化妆品", "required": True, "options": [no]}]}
    schema = {"data": {"model": {"category_properties": props}}}
    assert pipeline._resolve_publish_properties(schema, {}) == ({"88": [no]}, [])
    props["items"].clear()
    assert pipeline._resolve_publish_properties(schema, {"上架属性": {"是否为化妆品": "是"}}) == ({}, [])


@pytest.mark.parametrize("label", ["是否为化妆品", "是否为特殊用途化妆品"])
@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize("raw,expected", [
    (None, "否"), (" ", "否"), ([], "否"), ("否", "否"), ("不是", "否"),
    (["是", "否"], "否"), ("是", "是"), ([{"text": "是"}], "是"),
])
def test_cosmetic_fields_submit_yes_or_apply_required_default(label, required, raw, expected):
    # 两项各自判断，只有飞书明确填“是”才提交肯定值，否则必填补“否”、选填省略。
    yes = {"value_name": "是", "value_id": "11"}
    no = {"value_name": "否", "value_id": "12"}
    field = {"id": "91", "label": label, "required": required, "options": [yes, no]}
    schema = {"data": {"model": {"category_properties": {"items": [field]}}}}
    product = {"上架属性": {} if raw is None else {label: raw},
               "category_properties": {"91": [no if expected == "是" else yes]}}
    result = {"91": [yes if expected == "是" else no]} if required or expected == "是" else {}
    assert pipeline._resolve_publish_properties(schema, product) == (result, [])
    assert pipeline._appeal_properties(Mock(), None, schema, product, 22) == result


def test_color_sku_ids_survive_same_millisecond_collision(monkeypatch):
    """复现计量型卫生巾前两行引用相同编号，强制所有随机编号相同以消除测试偶然性。"""
    from doudian.publish import product

    monkeypatch.setattr(product, "_frontend_spec_id", lambda: "1798439255075355")
    names = ["计量型1包", "计量型2包", "计量型3包", "计量型2包+产褥垫"]
    skus = [{"name": name, "price": price, "stock": 100 + i, "code": f"pack-{i}"}
            for i, (name, price) in enumerate(zip(names, [9.9, 18.9, 27.9, 27.9], strict=True))]
    images = {name: f"pic-{i}" for i, name in enumerate(names)}
    plan = pipeline._SpecPlan("颜色分类", 2752, tuple({"cpv_id": 0, "type_name": "自定义"} for _ in names))
    groups, ids = pipeline._build_publish_specs(plan, skus, images)
    all_ids = [item["id"] for group in groups for item in [group, *group["spec_values"]]]
    assert len(set(all_ids)) == len(all_ids) == 7
    rows = pipeline._build_publish_sku_rows(skus, ids, {})
    for sku, value, row in zip(skus, groups[0]["spec_values"], rows, strict=True):
        assert row["spec_detail_ids"] == [value["id"]]
        assert (value["name"], value["img_url"], value["cpv_id"]) == (sku["name"], images[sku["name"]], 0)
        assert (row["code"], row["price"], row["stock_info"]["stock_num"]) == (
            sku["code"], str(sku["price"]), sku["stock"])


@pytest.mark.parametrize("ids", [["1", "1"], [["1", "2"], ["1", "2"]]])
def test_duplicate_sku_combination_blocked(ids):
    # 同一尺码可被多个 SKU 共用，只有完整组合重复才应阻止提交。
    skus = [{"name": name, "price": 10} for name in ("A", "B")]
    with pytest.raises(ValueError, match="SKU规格重复"):
        pipeline._build_publish_sku_rows(skus, ids, {})
