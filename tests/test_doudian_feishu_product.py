"""飞书商品适配 / 运费解析：纯函数单测。"""

from __future__ import annotations

# pathlib：临时 PNG。
from pathlib import Path

# struct：拼最小合法 PNG IHDR。
import struct

# zlib：IHDR 后需 CRC；用空 IDAT 即可被我们的读头逻辑跳过。
import zlib

from doudian.publish.feishu.product import (
    aspect_ratio_matches,
    category_names_from_product,
    fill_category_properties,
    match_freight_id_from_options,
    parse_freight_template_list,
    parse_freight_template_options,
    read_image_size,
    resolve_freight_id_safe,
    validate_main_image_aspects,
)
from doudian.publish.pipeline import attach_product_identity, build_product_link


def _write_png(path: Path, width: int, height: int) -> Path:
    """写入仅含 IHDR 的最小 PNG（无像素数据也对 read_image_size 足够）。"""

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # 1x1 空压缩块：读尺寸只看 IHDR，不依赖 IDAT 内容
    idat = zlib.compress(b"\x00" + b"\x00\x00\x00" * max(1, width), 9)
    raw = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(raw)
    return path


def test_category_names_from_full_path():
    assert category_names_from_product(
        {"完整类目": "母婴用品>孕产妇用品>待产用品"}
    ) == ["母婴用品", "孕产妇用品", "待产用品"]


def test_resolve_freight_id_from_name_map():
    report: dict = {"warn": []}
    fid, src = resolve_freight_id_safe(
        {"运费模版": "【包邮模版】何云天20231026"},
        report=report,
    )
    assert fid == 52287938
    assert src.startswith("名称映射")


def test_resolve_freight_id_fuzzy_and_config_fallback():
    report: dict = {"warn": []}
    fid, src = resolve_freight_id_safe(
        {"运费模版": "何云天20231026"},
        report=report,
    )
    assert fid == 52287938
    assert "映射" in src

    report2: dict = {"warn": []}
    fid2, src2 = resolve_freight_id_safe(
        {"运费模版": ""},
        config={"freight_id": 52287938},
        report=report2,
    )
    assert fid2 == 52287938
    assert src2 == "配置.freight_id"


def test_parse_and_match_freight_template_options():
    body = {
        "code": 0,
        "data": {
            "model": {
                "freight_id": {
                    "options": [
                        {"label": "【包邮模版】何云天20231026", "value": "52287938"},
                        {"label": "包邮", "value": "0"},
                    ],
                    "value": "52287938",
                }
            }
        },
    }
    opts, pref = parse_freight_template_options(body)
    assert pref == "52287938"
    assert len(opts) == 2
    fid, src = match_freight_id_from_options("何云天20231026", opts, preferred_value=pref)
    assert fid == 52287938
    assert "options" in src


def test_parse_and_match_freight_template_list():
    body = {
        "code": 0,
        "data": {
            "count": 2,
            "list": [
                {
                    "id": 52287938,
                    "template_name": "【包邮模版】何云天20231026",
                    "shop_id": 54172187,
                },
                {
                    "id": 0,
                    "template_name": "包邮",
                    "shop_id": 0,
                },
            ],
        },
    }
    opts = parse_freight_template_list(body)
    assert opts[0]["value"] == "52287938"
    fid, src = match_freight_id_from_options("何云天20231026", opts)
    assert fid == 52287938
    assert "映射" in src or "options" in src


def test_fill_category_properties_matches_label():
    defs = [
        {
            "id": "1687",
            "label": "品牌",
            "required": True,
            "options": [{"value_id": "1", "value_name": "哇爱"}],
        }
    ]
    props, warn = fill_category_properties(defs, {"品牌": "哇爱"})
    assert props["1687"][0]["value_name"] == "哇爱"
    assert not any("必填" in w for w in warn)


def test_build_product_link():
    url = build_product_link("3855579737938329914")
    assert "id=3855579737938329914" in url
    assert url.startswith("https://haohuo.jinritemai.com/")


def test_attach_product_identity():
    report: dict = {}
    attach_product_identity(report, 3855579737938329914)
    assert report["商品ID"] == "3855579737938329914"
    assert report["product_id"] == report["商品ID"]
    assert report["商品链接"] == report["product_url"]
    assert "id=3855579737938329914" in report["商品链接"]


def test_read_image_size_png(tmp_path: Path):
    p = _write_png(tmp_path / "sq.png", 800, 800)
    assert read_image_size(p) == (800, 800)


def test_aspect_ratio_matches():
    assert aspect_ratio_matches(800, 800, 1, 1)
    assert not aspect_ratio_matches(800, 1000, 1, 1)
    assert aspect_ratio_matches(750, 1000, 3, 4)
    assert not aspect_ratio_matches(1000, 1000, 3, 4)


def test_validate_main_image_aspects_ok_and_fail(tmp_path: Path):
    pc_ok = _write_png(tmp_path / "pc.png", 800, 800)
    phone_ok = _write_png(tmp_path / "phone.png", 750, 1000)
    assert validate_main_image_aspects(pc_paths=[pc_ok], phone_paths=[phone_ok]) == []

    pc_bad = _write_png(tmp_path / "pc_bad.png", 800, 1000)
    phone_bad = _write_png(tmp_path / "phone_bad.png", 800, 800)
    errs = validate_main_image_aspects(
        pc_paths=[pc_bad],
        phone_paths=[phone_bad],
    )
    assert any("电脑端主图" in e and "1:1" in e for e in errs)
    assert any("手机端主图" in e and "3:4" in e for e in errs)
