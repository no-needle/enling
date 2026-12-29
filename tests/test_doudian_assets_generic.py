"""素材包通用性：多产品共存、命名不规范、后缀不支持。

为什么单独测这四件事
--------------------
同一个上架工作目录（默认桌面 ``上架文件夹``）会被不同产品复用，结构完全一样，
只差目录名。历史上踩过的坑：

1. ``find_asset_root`` 取 ``os.walk`` 第一个命中 → 跑「本色刀纸」却拿到
   「会阴冲洗器」的素材，静默串图串规格；
2. ``prepare_product_assets`` 开头 ``clear_dir(work)`` → 把同目录里其它产品的
   素材包整块删掉；
3. ``list_images`` 纯字符串排序 → 不补零命名时 ``1, 10, 2, 3``；
4. 规格图严格同名 → 全角/半角括号差一点就静默不绑图。

这些都不是业务参数问题，而是「素材包兼容性」问题，所以用不联网的单测兜住。
"""

import shutil
from pathlib import Path

import pytest

from domains.product.assets import (
    AssetError,
    asset_name_hints,
    clear_dir,
    find_asset_root,
)
from applications.doudian_publish.src.feishu_product import (
    DEFAULT_FOLDERS,
    build_skus_from_product,
    list_images,
    list_unsupported_images,
    natural_sort_key,
    normalize_asset_name,
)


def _make_package(base: Path, product: str, *, spec_names=("默认",)) -> Path:
    """造一个只含空目录/空文件的素材包骨架。"""
    root = base / product / product
    for folder in DEFAULT_FOLDERS.values():
        (root / folder).mkdir(parents=True, exist_ok=True)
    for name in spec_names:
        (root / DEFAULT_FOLDERS["spec"] / f"{name}.jpg").write_bytes(b"")
    return root


def test_single_package_still_works(tmp_path):
    root = _make_package(tmp_path, "本色刀纸")
    assert find_asset_root(tmp_path, DEFAULT_FOLDERS["pc"]) == root


def test_multiple_packages_require_product_name(tmp_path):
    a = _make_package(tmp_path, "本色刀纸")
    _make_package(tmp_path, "会阴冲洗器")

    # 不给名字：不允许"取第一个"，必须报错并列出候选
    with pytest.raises(AssetError) as err:
        find_asset_root(tmp_path, DEFAULT_FOLDERS["pc"])
    assert "不唯一" in str(err.value)

    # 给产品名：选中本产品那一份
    picked = find_asset_root(
        tmp_path, DEFAULT_FOLDERS["pc"], names=["本色刀纸"]
    )
    assert picked == a


def test_asset_name_hints_from_task_params(tmp_path):
    product = {
        "销售产品": "本色刀纸",
        "选择素材": [{"text": "本色刀纸-20261121012"}],
        "链接编号": "LBLJ2026121420210",
    }
    hints = asset_name_hints(product, "本色刀纸.zip")
    assert hints[0] == "本色刀纸"
    assert "LBLJ2026121420210" in hints
    # 去重：zip 名与「销售产品」规范化后相同
    assert len([h for h in hints if normalize_asset_name(h) == "本色刀纸"]) == 1


def test_clear_dir_only_clears_given_subdir(tmp_path):
    keep = _make_package(tmp_path, "会阴冲洗器")
    own = _make_package(tmp_path, "本色刀纸")
    clear_dir(own)
    assert own.is_dir() and not any(own.iterdir())
    assert (keep / DEFAULT_FOLDERS["pc"]).is_dir()


def test_natural_sort_orders_two_before_ten(tmp_path):
    folder = tmp_path / "pc"
    folder.mkdir()
    for name in ("10.jpg", "2.jpg", "1.jpg", "3.jpg"):
        (folder / name).write_bytes(b"")
    assert [p.name for p in list_images(folder)] == ["1.jpg", "2.jpg", "3.jpg", "10.jpg"]
    # 中英混排不抛 TypeError（(0,str)/(1,int) 打标签）
    (folder / "独立包装_02.jpg").write_bytes(b"")
    sorted([p.name for p in list_images(folder)], key=natural_sort_key)


def test_spec_image_matching_tolerates_bracket_width_and_spaces(tmp_path):
    spec_dir = tmp_path / "规格图"
    spec_dir.mkdir()
    # 文件名用全角括号 + 空格，规格名用半角括号
    (spec_dir / "刀纸250g4包 【2斤】.jpg").write_bytes(b"")
    (spec_dir / "刀纸250g8包【4斤】.jpg").write_bytes(b"")
    product = {
        "规格模板_list": {
            "刀纸250g4包[2斤]": {"价格": 19.9, "现货库存": 1},
            "刀纸250g8包[4斤]": {"价格": 36.9, "现货库存": 1},
            "刀纸500g1包[1斤]": {"价格": 9.9, "现货库存": 1},
        }
    }
    skus = build_skus_from_product(product, spec_dir)
    by_name = {s["name"]: s["_spec_path"] for s in skus}
    assert Path(by_name["刀纸250g4包[2斤]"]).name == "刀纸250g4包 【2斤】.jpg"
    assert Path(by_name["刀纸250g8包[4斤]"]).name == "刀纸250g8包【4斤】.jpg"
    assert by_name["刀纸500g1包[1斤]"] == ""


def test_unsupported_suffixes_are_reported_not_silently_dropped(tmp_path):
    folder = tmp_path / "white"
    folder.mkdir()
    (folder / "ok.jpg").write_bytes(b"")
    (folder / "bad.webp").write_bytes(b"")
    assert [p.name for p in list_images(folder)] == ["ok.jpg"]
    assert [p.name for p in list_unsupported_images(folder)] == ["bad.webp"]
