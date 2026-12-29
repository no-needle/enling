"""核对抖店素材分流及影刀的比例门禁。"""

# struct.pack 生成带指定尺寸的 PNG 文件头，用于测试仓库已有的头部解析器。
from struct import pack

from applications.doudian_publish.src.feishu_product import validate_main_image_aspects
from applications.doudian_publish.src.pipeline import _detail_image_paths, _spec_image_size_errors
from doudian.publish.product import build_publish_model


def test_detail_first_is_kept_without_mixing_main_images(tmp_path):
    folder = tmp_path / "detail"
    folder.mkdir()
    main = tmp_path / "pc.jpg"
    first = tmp_path / "detail-first.jpg"
    slice_image = folder / "02.jpg"
    for path in (main, first, slice_image):
        path.touch()
    assert _detail_image_paths(folder, first, [main]) == [first, slice_image]
    assert _detail_image_paths(folder, main, [main]) == [main, slice_image]


def test_strict_image_ratios(tmp_path):
    def image(name, width, height):
        path = tmp_path / name
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + pack(">I4sII", 13, b"IHDR", width, height))
        return path

    pc = image("pc.png", 800, 800)
    mobile = image("mobile.png", 600, 800)
    spec = image("spec.png", 801, 800)
    # 即使实际只上传第一张，后续白底图偏差一个像素也要在下载后指出。
    errors = validate_main_image_aspects(pc_paths=[], phone_paths=[], white_paths=[pc, spec], tol=0)
    assert len(errors) == 1 and "白底图" in errors[0] and "801x800" in errors[0]
    assert not validate_main_image_aspects(pc_paths=[pc], phone_paths=[mobile], tol=0)
    assert validate_main_image_aspects(pc_paths=[spec], phone_paths=[pc], tol=0)
    assert _spec_image_size_errors([spec]) == ["规格图尺寸不符合1:1要求: spec.png 实际=801x800"]


def test_api_payload_keeps_image_fields_separate():
    model = build_publish_model(
        goods_category={}, title="测试", pic_urls=["https://example.invalid/pc.jpg"],
        price=1, stock=1, freight_id=1, main_image_three_to_four_urls=["https://example.invalid/mobile.jpg"],
        description_image_urls=["https://example.invalid/detail.jpg"], wrap_values=False,
    )
    assert "pc.jpg" in str(model["pic"]) and "mobile.jpg" not in str(model["pic"])
    assert "mobile.jpg" in str(model["main_image_three_to_four"])
    assert "detail.jpg" in model["description"] and "pc.jpg" not in model["description"]


def test_spec_images_bind_to_spec_values_not_sku_pic():
    from doudian.publish.product import build_spec_detail

    spec_detail, value_ids = build_spec_detail(
        spec_name="规格",
        values=["刀纸250g4包【2斤】", "刀纸250g8包【4斤】"],
        value_images={"刀纸250g4包【2斤】": "https://example.invalid/a.jpg"},
    )
    values = spec_detail[0]["spec_values"]
    assert values[0]["img_url"].endswith("/a.jpg")
    assert "img_url" not in values[1]
    assert value_ids[0] == values[0]["id"]
    assert spec_detail[1]["is_default"] is True
    from applications.doudian_publish.src.pipeline import _build_publish_sku_rows

    skus = [
        {"name": "一盒", "price": 1, "stock": 1},
        {"name": "两盒", "price": 2, "stock": 3},
        {"name": "三盒", "price": 3, "stock": 4},
    ]
    rows = _build_publish_sku_rows(skus, ["one", "two", "three"], {
        "两盒": "https://example.invalid/two.jpg",
        "一盒": "https://example.invalid/one.jpg",
    })
    assert rows[0]["spec_detail_ids"] == ["one"]
    assert rows[0]["sku_pic"][0].endswith("/one.jpg")
    assert rows[1]["spec_detail_ids"] == ["two"]
    assert rows[1]["sku_pic"][0].endswith("/two.jpg")
    assert "sku_pic" not in rows[2]
