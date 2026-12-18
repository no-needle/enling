"""离线复现影刀先取推荐类目表单、再切换至飞书类目的两次 getSchema。

保留真实选类、HTTP 请求组装和预演文件生成，分别核对切换所需的旧表单值、
新表单确认的申诉状态，以及最终销售规格与 SKU 图片的关联。
"""

# json.loads 读取最终预演包，避免只检查中间结果而遗漏提交时的字段覆盖。
import json
# struct.pack 按 PNG 的大端格式写入宽高，临时素材可经过真实的图片比例校验。
from struct import pack
# unittest.mock 在 HTTP 客户端边界返回模拟表单，测试不读取登录态或访问店铺。
from unittest.mock import Mock

# pytest 分别模拟平台确认和拒绝申诉，临时目录隔离每次运行的预演文件。
import pytest

from doudian.publish import category, pipeline


def _schema_response(leaf, appeal, spec):
    """模拟发布页返回的表单，特意保留首表的普通操作类型，防止切换时误沿用。"""
    response = Mock(headers={})
    payload = {"code": 0, "data": {
        "context": {
            "category_id": str(leaf), "feature": {"session_publish_id": "offline-session"},
            "operation_type": "select_normal,normal" if leaf == 11 else "select_normal,category_switch",
        },
        "model": {
            "goods_category": {"value": {"category_leaf_id": leaf}},
            "goods_category_appeal": {"value": appeal, "available": True, "disabled": False},
            "spec_detail": spec,
        },
    }}
    # 模拟 HTTP 解码后得到独立对象，防止被测代码原地修改旧规格时连预期值也一起改掉。
    response.json.return_value = json.loads(json.dumps(payload))
    return response


@pytest.mark.parametrize("confirmed", [True, False], ids=["preview", "appeal-rejected"])
def test_switch_to_feishu_category_before_building_skus(tmp_path, monkeypatch, confirmed):
    # 两个叶子均可用。飞书按名称解析到 22，平台仅推荐 11，必须经过一次显式切换。
    tree = {
        0: [{"id": 1, "level": 1, "name": "家居", "enable": 1}],
        1: [{"id": 2, "level": 2, "name": "收纳", "enable": 1}],
        2: [{"id": 11, "level": 3, "name": "收纳盒", "enable": 1, "is_leaf": True},
            {"id": 22, "level": 3, "name": "收纳袋", "enable": 1, "is_leaf": True}],
    }
    # 类目解析与推荐核验各自引用了子节点查询，二者共用同一棵模拟树。
    children = Mock(side_effect=lambda client, cid=0: tree[int(cid)])
    monkeypatch.setattr(category, "list_category_children", children)
    monkeypatch.setattr(pipeline, "list_category_children", children)
    client = Mock()
    client.build_common_params.return_value = {}
    pub = pipeline.ProductPublisher(client)
    pub.publish_id = "offline-publish"
    pub.predict_category_n_until_done = Mock(return_value={"code": 0, "data": {
        "candidate_category_details": [{"first_cid": 1, "second_cid": 2, "third_cid": 11, "status": 0}],
        "support_category_appeal": True, "is_hit_category_appeal_num_limit": False,
    }})
    pub.get_freight_template_list = Mock(return_value={"data": []})
    pub.add_with_schema = Mock(return_value={})
    monkeypatch.setattr(pipeline, "ProductPublisher", Mock(return_value=pub))
    for hook in ("_soft_recommend_title", "_soft_image_checks", "_soft_title_badword", "simulate_manual_prefetch"):
        monkeypatch.setattr(pipeline, hook, Mock())
    monkeypatch.setattr(pipeline, "sleep_after_uploads", Mock(return_value=0))
    monkeypatch.setattr(pipeline, "_upload_paths", lambda pub, paths, *a, **kw: [
        f"https://example.invalid/{path.name}" for path in paths
    ])

    # 影刀切换时回传旧表单的值。新表单的 items 与 value 顺序相反，不能按下标借用其他组的权限。
    old_groups = [{"id": "10000", "name": "版本", "cp_id": 326, "spec_values": []}]
    new_spec = {
        "additions": {"all_spec_pic_required": True},
        "items": [
            {"id": "30001", "additions": {"name": "版本", "cp_id": 326, "support_diy": False}},
            {"id": "30000", "additions": {"name": "颜色分类", "cp_id": 2752, "support_diy": True}},
        ],
        "value": [
            {"id": "30000", "name": "颜色分类", "cp_id": 2752, "spec_values": []},
            {"id": "30001", "name": "版本", "cp_id": 326, "spec_values": []},
        ],
    }
    client.post.side_effect = [
        _schema_response(11, False, {"value": old_groups}),
        _schema_response(22, confirmed, new_spec),
    ]
    names = ("单只装", "两只装")
    for key, stems in (("pc", ("1", "2", "3")), ("spec", names)):
        folder = tmp_path / pipeline.DEFAULT_FOLDERS[key]
        folder.mkdir()
        for stem in stems:
            (folder / f"{stem}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + pack(">I4sII", 13, b"IHDR", 800, 800))
    product = {
        "链接长标题": "测试收纳袋", "完整类目": "家居>收纳>收纳袋", "freight_id": 1,
        "规格参数名": ["颜色分类"],
        "规格模板_list": {
            name: {"规格参数1-名称": "颜色分类", "价格": i + 1, "现货库存": 10, "聚水潭_编码": f"sku-{i}"}
            for i, name in enumerate(names)
        },
    }
    # 成功时只预演。拒绝时打开提交开关，验证是类目核验本身阻止了提交。
    report = pipeline.publish_product(product, client=client, asset_dir=tmp_path, report_dir=tmp_path,
                                      do_submit=not confirmed, include_sku_pic=True)
    pub.add_with_schema.assert_not_called()
    schemas = [call.kwargs["json"] for call in client.post.call_args_list
               if call.args[0] == "/product/tproduct/getSchema"]
    assert [body["context"]["category_id"] for body in schemas] == ["11", "22"], report["block"]
    first, switch = schemas
    assert first["model"]["goods_category_appeal"]["value"] is False
    assert switch["context"]["operation_type"] == "select_normal,category_switch"
    assert switch["context"]["feature"]["session_publish_id"] == "offline-session"
    assert switch["model"]["goods_category"]["value"]["category_leaf_id"] == 11
    assert switch["model"]["spec_detail"]["value"] == old_groups
    assert switch["model"]["goods_category_appeal"]["value"] is True

    preview = tmp_path / "publish_model_yingdao.json"
    if not confirmed:
        assert any("申诉" in reason or "申请" in reason for reason in report["block"]), report["block"]
        assert not preview.exists()
        return
    assert not report["block"], report["block"]
    assert report["schema_context"]["category_id"] == "22"
    assert report["goods_category"]["category_leaf_id"] == 22
    model = json.loads(preview.read_text(encoding="utf-8"))
    assert model["goods_category"]["value"]["category_leaf_id"] == 22
    assert model["goods_category_appeal"]["value"] is True
    # 影刀保留默认组，但它不能作为额外的可售规格参与 SKU 组合。
    groups = model["spec_detail"]["value"]
    default, = [group for group in groups if group.get("is_default")]
    assert default["invalid"] is True
    color, = [group for group in groups if group["name"] == "颜色分类"]
    assert color["cp_id"] == 2752
    rows = model["sku_detail"]["value"]
    # 平台销售规格的图片挂在规格值上。即使打开旧版 SKU 图开关，也应通过临时 ID 关联，避免重复送图。
    for i, (name, value, row) in enumerate(zip(names, color["spec_values"], rows, strict=True)):
        assert (value["name"], value["type_name"], value["cpv_id"]) == (name, "自定义", 0)
        assert value["img_url"] == f"https://example.invalid/{name}.png"
        assert row["code"] == f"sku-{i}"
        assert row["spec_detail_ids"] == [value["id"]]
        assert "sku_pic" not in row
