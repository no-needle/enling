"""验证正式上架前的店铺确认、运费模板和详情图参数。"""

import pytest  # pytest 参数化覆盖发布前的拒绝条件。

from applications.tmall_publish.src.base import AutoPublishError
from applications.tmall_publish.src.freight import _apply_publish_freight
from applications.tmall_publish.src.images import _apply_sku_package_spec
from applications.tmall_publish.src.images import _publish_detail_paths
from applications.tmall_publish.src.session import _verify_publish_shop
from applications.tmall_publish.src.workflow import _normalize_age_measurement, _upload_publish_asset


def test_upload_user_validation_stops_before_fallback(monkeypatch):
    from tmall.publish import upload
    from tmall.publish.upload import UploadValidationError

    def require_validation(*args, **kwargs):
        raise UploadValidationError(
            "stream-upload 要求用户验证",
            source="stream-upload",
            ret=["FAIL_SYS_USER_VALIDATE", "RGV587_ERROR::SM::测试"],
            punish_url="https://stream-upload.taobao.com/punish?x5secdata=完整票据",
        )

    def unexpected_fallback(*args, **kwargs):
        pytest.fail("平台要求验证后不应继续调用备用上传接口")

    monkeypatch.setattr(upload, "upload_image_stream", require_validation)
    monkeypatch.setattr(upload, "upload_image_local", unexpected_fallback)
    with pytest.raises(UploadValidationError, match="要求用户验证") as raised:
        _upload_publish_asset(None, "main.jpg", referer="", slot="main")
    assert raised.value.punish_url.endswith("完整票据")


def test_age_measurement_uses_publish_page_range_format():
    column = {"name": "p-20017", "uiType": "taoSirProp",
              "expression": [{"type": "input"}, {"type": "operator", "text": "-"}, {"type": "input"}],
              "units": [{"value": 456, "text": "个月"}]}
    schema = {"window_json": {"models": {"itemProp": {"dataSource": [column]}}}}
    form = {"itemProp": {"p-20017": '{"最小":"6","最大":"24","单位":"个月"}'}}
    _normalize_age_measurement(schema, form)
    assert form["itemProp"]["p-20017"] == "6-24个月"


@pytest.mark.parametrize("column_name, empty_sku_column, submit_field", [
    ("skuParam_p-122276080", False, "skuParam_p-122276080"),
    ("p-122276080", False, "skuParam_p-122276080"),
    ("p-123", True, "skuParam_p-123"),
])
def test_care_pad_sku_package_spec_uses_schema_option(column_name, empty_sku_column, submit_field):
    option = {"text": "包装规格", "value": 23585536770}
    schema = {"window_json": {"components": {"sku": {"props": {"columns": {
        column_name: {"name": column_name, "label": "规格类型", "dataSource": [option]},
    }}}}}}
    if empty_sku_column:
        schema["window_json"]["components"]["sku"]["props"]["columns"][submit_field] = {
            "name": submit_field, "label": "规格类型", "dataSource": [],
        }
    rows = [{"props": [{"text": name}]} for name in ("10片", "20片", "30片")]
    _apply_sku_package_spec(schema, {"sku": rows}, ["待产用品", "看护垫/一次性床垫"])
    assert [row[submit_field] for row in rows] == [option] * 3


def test_care_pad_sku_package_spec_preserves_live_option_label():
    field = "skuParam_p-122276080"
    option = {"text": "小包装/规格", "value": "23585536770"}
    schema = {"window_json": {"components": {"sku": {"columns": [
        {"name": field, "label": "规格类型", "dataSource": [option]},
    ]}}}}
    row = {"props": [{"text": "10片"}]}
    _apply_sku_package_spec(schema, {"sku": [row]}, ["看护垫/一次性床垫"])
    assert row[field] == option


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
        "models": {"tmExtractWay": {"props": {"options": [{"text": "免邮", "value": "223344"}]}}},
        "form_values": {"tmExtractWay": {"value": ["2"], "logistics": {"buyer": {"template": {"value": "11"}}}}},
    }
    form = {}
    _apply_publish_freight(form, schema, template_name="免邮", template_id="")
    assert form["tmExtractWay"]["logistics"]["buyer"]["template"]["value"] == "223344"
    assert schema["form_values"]["tmExtractWay"]["logistics"]["buyer"]["template"]["value"] == "11"
    with pytest.raises(AutoPublishError):
        _apply_publish_freight({}, schema, template_name="未知模板", template_id="")


def test_freight_matches_components_tm_extract_way():
    """真实 publish.htm：选项在 components，不在 models.tmExtractWay。"""
    schema = {
        "models": {},
        "form_values": {
            "tmExtractWay": {
                "value": ["2"],
                "logistics": {"value": "1", "buyer": {"value": "1", "template": {"value": "1"}}},
            }
        },
        "window_json": {
            "components": {
                "tmExtractWay": {
                    "props": {
                        "subItems": [
                            {
                                "name": "logistics",
                                "subItems": [
                                    {
                                        "name": "buyer",
                                        "subItems": [
                                            {
                                                "name": "template",
                                                "uiType": "template",
                                                "dataSource": [
                                                    {
                                                        "value": "52799572370",
                                                        "text": "哇爱旗舰店模板【王硕宇】【0925】",
                                                    }
                                                ],
                                            }
                                        ],
                                    }
                                ],
                            }
                        ]
                    }
                }
            }
        },
    }
    form = {}
    _apply_publish_freight(
        form,
        schema,
        template_name="哇爱旗舰店模板【王硕宇】【0925】",
        template_id="",
    )
    assert (
        form["tmExtractWay"]["logistics"]["buyer"]["template"]["value"]
        == "52799572370"
    )


def test_freight_falls_back_to_refresh_api(monkeypatch):
    from types import SimpleNamespace

    from applications.tmall_publish.src import freight as mod

    schema = {
        "cat_id": "121414004",
        "global": {"catId": "121414004", "id": "1"},
        "form_values": {"tmExtractWay": {"value": ["2"], "logistics": {"buyer": {"template": {"value": "1"}}}}},
        "window_json": {"components": {}},
    }

    class _Resp:
        def json(self):
            return {
                "success": True,
                "data": {
                    "dataSource": [
                        {"value": "52799572370", "text": "哇爱旗舰店模板【王硕宇】【0925】"}
                    ]
                },
            }

    client = SimpleNamespace(post=lambda *args, **kwargs: _Resp())
    form = {}
    mod._apply_publish_freight(
        form,
        schema,
        template_name="哇爱旗舰店模板【王硕宇】【0925】",
        template_id="",
        client=client,
    )
    assert form["tmExtractWay"]["logistics"]["buyer"]["template"]["value"] == "52799572370"

def test_details_are_separate_from_main_image():
    assert _publish_detail_paths(
        {"detail_image_paths": ["detail-1.jpg", "detail-2.jpg"]}, {}, None, download_media=False,
    ) == ["detail-1.jpg", "detail-2.jpg"]


def test_missing_schema_required_attribute_is_reported():
    from applications.tmall_publish.src.validation import _check_required_publish_attrs

    schema = {"itemProp": [{"id": "p-123", "label": "材质", "required": True}]}
    with pytest.raises(AutoPublishError, match="材质"):
        _check_required_publish_attrs(schema, {"itemProp": {}})
    _check_required_publish_attrs(schema, {"itemProp": {"p-123": {"value": "1"}}})


def test_media_ratio_checks_pixels(monkeypatch):
    # 用内存图像模拟解码，比例检查不依赖真实素材。
    import cv2
    import numpy as np

    from applications.tmall_publish.src.images import _validate_publish_image_ratio

    monkeypatch.setattr(np, "fromfile", lambda *args, **kwargs: np.array([1], dtype=np.uint8))
    monkeypatch.setattr(cv2, "imdecode", lambda *args: np.zeros((800, 600, 3), dtype=np.uint8))
    _validate_publish_image_ratio(["mobile.png"], width_ratio=3, height_ratio=4, label="手机主图")
    with pytest.raises(AutoPublishError, match="需要 1:1"):
        _validate_publish_image_ratio(["main.png"], width_ratio=1, height_ratio=1, label="电脑主图")


def test_natural_image_order_and_empty_enum_value():
    # Path 只构造文件名，无需创建真实素材。
    from pathlib import Path

    from applications.tmall_publish.src.validation import _check_required_publish_attrs
    from applications.tmall_publish.src.images import _image_order

    files = [Path("10.jpg"), Path("2.jpg"), Path("01.jpg")]
    assert [path.name for path in sorted(files, key=_image_order)] == ["01.jpg", "2.jpg", "10.jpg"]
    schema = {"itemProp": [{"id": "p-123", "label": "材质", "required": True}]}
    with pytest.raises(AutoPublishError, match="材质"):
        _check_required_publish_attrs(schema, {"itemProp": {"p-123": {"value": ""}}})


def test_formal_success_without_item_id_parses_empty_and_feishu_fails_as_data_error(
    monkeypatch,
):
    """success 无 primaryId 时解析不出商品 ID；失败回写必须是「数据异常」。"""
    # SimpleNamespace 拼飞书 loader 替身，核对写入字段。
    from types import SimpleNamespace

    from tmall.publish.draft import parse_draft_response
    from applications.tmall_publish.src import feishu_writeback

    parsed = parse_draft_response(
        {"models": {"globalMessage": {"type": "success", "successUrl": "success.htm"}}}
    )
    assert parsed["ok"] is True
    assert not parsed.get("itemId")

    updates = []
    loader = SimpleNamespace(
        update_publish_status=lambda record_id, **fields: updates.append(fields),
        app_token="mock-app",
        product_table="mock-table",
    )
    monkeypatch.setattr(feishu_writeback, "build_tmall_feishu_loader", lambda: loader)
    out = feishu_writeback.write_publish_result(
        "rec-test",
        ok=False,
        item_id=None,
        submit_mode="formal",
        error="正式提交返回 success，但响应中未解析到商品 ID",
    )
    assert out["ok"] is True
    assert out["status"] == "数据异常"
    assert updates[0]["status"] == "数据异常"
    assert "已提交待核验" not in str(updates)


def test_shop_uses_authenticated_workbench_when_schema_has_no_name(monkeypatch):
    monkeypatch.delenv("TMALL_SHOP_INFO_PATH", raising=False)
    _verify_publish_shop(None, {"models": {"global": {}}}, "哇爱旗舰店", browser_shop="哇爱旗舰店")
    with pytest.raises(AutoPublishError, match="所属店铺"):
        _verify_publish_shop(None, {}, "哇爱旗舰店", browser_shop="其他店铺")
    # 发布站明确返回不同店名时，不能拿工作台店名覆盖矛盾证据。
    with pytest.raises(AutoPublishError, match="所属店铺"):
        _verify_publish_shop(
            None, {"models": {"global": {"shopName": "其他店铺"}}},
            "哇爱旗舰店", browser_shop="哇爱旗舰店",
        )


def test_sku_images_match_name_and_bind_both_platform_fields():
    # Path 用于模拟素材 ZIP 解压后的文件名。
    from pathlib import Path

    from applications.tmall_publish.src.images import _bind_uploaded_sku_images
    from applications.tmall_publish.src.images import _resolve_sku_image_paths

    skus = [{"name": "两盒"}, {"name": "一盒"}]
    paths = _resolve_sku_image_paths(
        {"sku_image_paths": {"两盒": "explicit.png"}}, {}, skus,
        [Path("一盒.jpg"), Path("两盒.jpg"), Path("未上架.jpg")], None,
    )
    assert paths == {"一盒": "一盒.jpg", "两盒": "explicit.png"}
    items = [{"text": name} for name in ("一盒", "两盒")]
    sku_rows = [{"props": [{"text": name}]} for name in ("两盒", "一盒")]
    fields = {"customSaleProp": [{"items": items}], "sku": sku_rows}
    _bind_uploaded_sku_images(fields, {
        "两盒": {"url": "https://example.invalid/two.png", "pix": "800x800"},
        "一盒": {"url": "https://example.invalid/one.jpg"},
    })
    assert items[0]["img"].endswith("/one.jpg")
    assert items[1]["pix"] == "800x800"
    assert sku_rows[0]["skuPicture"][0]["url"].endswith("/two.png")
    assert sku_rows[1]["props"][0]["img"].endswith("/one.jpg")


def test_ambiguous_sku_images_are_rejected():
    from pathlib import Path

    from applications.tmall_publish.src.images import _resolve_sku_image_paths

    with pytest.raises(AutoPublishError, match="多张同名"):
        _resolve_sku_image_paths({}, {}, [{"name": "两盒"}], [Path("两盒.jpg"), Path("两盒.png")], None)


@pytest.mark.parametrize("expired", [False, True])
def test_saved_shop_session_must_pass_live_probe(monkeypatch, expired):
    # SimpleNamespace 模拟本地缓存路径和 HTTP 客户端，测试不访问真实店铺。
    from types import SimpleNamespace

    from applications.tmall_publish.src.validation import _try_cached_publish_client
    from tmall import client, publish
    from tmall.publish import category

    path = SimpleNamespace(is_file=lambda: True)
    calls = []
    saved = SimpleNamespace(load_session=lambda candidate: calls.append(candidate))

    def probe(current):
        assert current is saved
        calls.append("probe")
        if expired:
            raise publish.PublishError("sessionExpired")

    monkeypatch.setattr(client, "TmallClient", lambda: saved)
    monkeypatch.setattr(category, "list_category_children", probe)
    assert _try_cached_publish_client(path) is (None if expired else saved)
    assert calls == [path, "probe"]


def test_shop_session_files_are_separate_and_safe():
    from applications.tmall_publish.src.validation import _shop_session_path

    first = _shop_session_path("../第一店")
    second = _shop_session_path("第二店")
    assert first.parent == second.parent
    assert first != second
    assert first.name.endswith(".tmall_session.json")
    assert "第一店" not in first.name


def test_mobile_slot_auto_detects_three_to_four_list():
    """抓包类目常见 threeToFourImages 顶层 list，不绑死某一商品。"""
    from applications.tmall_publish.src.images import _apply_mobile_images
    from applications.tmall_publish.src.images import _limit_publish_images
    from applications.tmall_publish.src.images import _resolve_mobile_image_slot

    schema = {
        "form_values": {
            "mainImagesGroup": {"images": []},
            "guideImageGroup": {"images": []},
            "threeToFourImages": [],
        }
    }
    field, shape, template = _resolve_mobile_image_slot(schema, {})
    assert field == "threeToFourImages"
    assert shape == "list"
    assert template == []

    form = dict(schema["form_values"])
    _apply_mobile_images(
        form,
        field=field,
        shape=shape,
        template=template,
        images=[{"url": "u1", "pix": "750x1000", "name": "a.jpg"}],
    )
    assert form["threeToFourImages"] == [
        {"url": "u1", "pix": "750x1000", "name": "a.jpg"}
    ]
    # 电脑主图 / 白底不得被改写。
    assert form["mainImagesGroup"] == {"images": []}
    assert form["guideImageGroup"] == {"images": []}

    # 手机主图超过 5 张时截断，避免 CHK_IMAGE_MAX_ITEMS。
    six = [f"m{i}.jpg" for i in range(6)]
    assert _limit_publish_images(six, label="手机主图") == six[:5]
    form2 = {"threeToFourImages": []}
    uploads = [{"url": f"u{i}", "pix": "750x1000", "name": f"{i}.jpg"} for i in range(6)]
    _apply_mobile_images(
        form2, field="threeToFourImages", shape="list", template=[], images=uploads,
    )
    assert len(form2["threeToFourImages"]) == 5


def test_mobile_slot_reads_fields_when_absent_from_form_values():
    """真实 publish.htm：threeToFourImages 在 __fields__/components，初值 formValues 无键。"""
    from applications.tmall_publish.src.images import _resolve_mobile_image_slot

    schema = {
        "form_values": {
            "mainImagesGroup": {"images": []},
            "guideImageGroup": {"images": []},
        },
        "fields": [
            "mainImagesGroup",
            "threeToFourImages",
            "guideImageGroup",
            "descForShenbiMobile",
        ],
        "window_json": {
            "components": {
                "threeToFourImages": {
                    "props": {
                        "name": "threeToFourImages",
                        "uiType": "simplyImages",
                        "label": "3:4主图",
                        "rule": {"ratio": "3:4"},
                        "uploadConfig": {"aspectRatio": "3:4"},
                    }
                }
            }
        },
    }
    field, shape, template = _resolve_mobile_image_slot(schema, {})
    assert field == "threeToFourImages"
    assert shape == "list"
    assert template is None


def test_mobile_slot_supports_dict_images_and_explicit_field():
    from applications.tmall_publish.src.base import AutoPublishError
    from applications.tmall_publish.src.images import _apply_mobile_images
    from applications.tmall_publish.src.images import _resolve_mobile_image_slot

    schema = {
        "form_values": {
            "verticalImageGroup": {"images": [], "extra": 1},
            "other": None,
        }
    }
    field, shape, template = _resolve_mobile_image_slot(schema, {})
    assert field == "verticalImageGroup"
    assert shape == "dict_images"

    form = dict(schema["form_values"])
    _apply_mobile_images(
        form,
        field=field,
        shape=shape,
        template=template,
        images=[{"url": "m", "name": "m.jpg"}],
    )
    assert form["verticalImageGroup"] == {"images": [{"url": "m", "name": "m.jpg"}], "extra": 1}

    # 显式字段优先；误指电脑主图应拒绝。
    with pytest.raises(AutoPublishError, match="电脑主图"):
        _resolve_mobile_image_slot(schema, {"mobile_image_field": "mainImagesGroup"})

    # 无线图位时返回 None（调用方决定跳过或报错）。
    assert _resolve_mobile_image_slot({"form_values": {"title": "x"}}, {}) is None


def test_mobile_slot_rejects_ambiguous_candidates():
    from applications.tmall_publish.src.base import AutoPublishError
    from applications.tmall_publish.src.images import _resolve_mobile_image_slot

    schema = {
        "form_values": {
            "mobileImageA": [],
            "mobileImageB": [],
        }
    }
    with pytest.raises(AutoPublishError, match="多个手机"):
        _resolve_mobile_image_slot(schema, {})


def test_standalone_assets_ignore_old_cover_fields_and_preserve_detail_order(monkeypatch):
    # Path 只用于断言素材目录分流，测试无需写入磁盘。
    from pathlib import Path

    from applications.tmall_publish.src.images import _publish_asset_paths
    from applications.tmall_publish.src import feishu_map

    tmp_path = Path("mock-assets")
    monkeypatch.setattr(
        feishu_map, "download_main_image",
        lambda task, *, workdir: workdir / task["素材主图"][0]["name"],
    )
    detail_cover = {"name": "cover.jpg"}
    paths = _publish_asset_paths({}, {
        "主图首图-电脑": [{"name": "pc.jpg"}],
        "主图首图-手机": [{"name": "mobile.jpg"}],
        "素材主图": [{"name": "main.jpg"}],
        "详情页首图": [detail_cover],
        "详情图": [detail_cover, {"name": "slice.jpg"}],
    }, tmp_path)
    assert paths["main"] == [str(tmp_path / "main" / "main.jpg")]
    assert paths["mobile"] == []
    assert paths["detail"] == [
        str(tmp_path / "detail-0" / "cover.jpg"),
        str(tmp_path / "detail-1" / "slice.jpg"),
    ]


def test_draft_writeback_only_updates_remark(monkeypatch):
    # Mock 只记录回写字段，避免测试连接真实多维表。
    from unittest.mock import Mock

    from applications.tmall_publish.src.validation import _write_warehouse_draft_note
    from applications.tmall_publish.src import feishu_writeback

    loader = Mock(app_token="app", product_table="product")
    monkeypatch.setattr(feishu_writeback, "build_tmall_feishu_loader", lambda: loader)
    assert _write_warehouse_draft_note("record", "123")["ok"]
    loader.client.update_record.assert_called_once_with(
        "app", "product", "record", {"备注": "天猫仓库草稿已保存，未正式上架（草稿 ID：123）"},
    )
