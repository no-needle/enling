"""商品提交（pdd.publish.commit）：三条硬约束、body 组装、克隆路径。

全部用 fake client，不打外网。重点覆盖写错就 4000000 的三处：
``gallery`` 对象数组、单 SKU 的 ``spec`` 留空、金额分/元双写。
"""

from __future__ import annotations

import json

import pytest

from pdd.publish.commit import (
    CommitError,
    GalleryImage,
    GoodsCommit,
    GoodsDraft,
    Sku,
    SpecItem,
    build_body,
    cents_to_yuan,
    create_goods,
    yuan_to_cents,
)


class FakeClient:
    """记录请求；``response`` 可按路径预置。"""

    def __init__(self, responses: dict[str, dict] | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._responses = responses or {}

    def api_post(self, path: str, *, json_body=None, **kwargs):  # noqa: ANN001
        self.calls.append((path, json_body))
        return self._responses.get(path, {"success": True, "error_code": 1000000, "result": True})


def _draft(**kw) -> GoodsDraft:
    base = dict(
        goods_id=1034788762015,
        goods_commit_id="207241338050",
        goods_name="婴儿布尿裤 可洗透气",
        tiny_name="婴儿布尿裤可洗透气",
        cat_id=19301,
        cat_ids=[19298, 19299, 19301, 0],
        cats=["婴童尿裤", "布尿裤/尿垫", "布尿裤", None],
        image_url="https://pfs.example/a.jpeg",
        gallery=[GalleryImage(url="https://pfs.example/b.jpeg")],
        market_price=3990,
        weight=0.5,
        skus=[Sku(price=3990, multi_price=2990, quantity=1000, weight=500)],
    )
    base.update(kw)
    return GoodsDraft(**base)


# ─────────────────────────────────────────────────── 金额换算


def test_cents_to_yuan_formats_two_decimals():
    # 实现刻意去掉无意义零尾巴（与真机抓包的 "29.9" 一致，服务端接受）
    assert cents_to_yuan(2990) == "29.9"
    assert cents_to_yuan(3000) == "30"
    assert cents_to_yuan(0) == "0"


def test_yuan_to_cents_rounds():
    assert yuan_to_cents("29.9") == 2990
    assert yuan_to_cents(29.9) == 2990


# ─────────────────────────────────────────────────── body 组装


def test_build_body_gallery_is_object_array():
    """``gallery`` 必须是对象数组且 type 为整数 ≥1，字符串数组直接 4000000。"""
    body = build_body(_draft())
    gallery = body["gallery"]
    assert isinstance(gallery, list) and gallery
    assert isinstance(gallery[0], dict)
    assert gallery[0]["type"] == 1
    assert gallery[0]["url"].startswith("https://")


def test_build_body_single_sku_spec_must_be_empty_string():
    """单 SKU 的 ``spec`` 必须是空字符串（填中文规格名会 4000000）。"""
    body = build_body(_draft())
    assert body["skus"][0]["spec"] == ""


def test_build_body_multi_sku_spec_is_object_array():
    sku = Sku(
        price=3090,
        multi_price=2990,
        quantity=10,
        weight=500,
        spec=[SpecItem(parent_id=1216, parent_name="尺寸", spec_id=0, spec_name="S")],
    )
    body = build_body(_draft(skus=[sku]))
    spec = body["skus"][0]["spec"]
    assert isinstance(spec, list)
    # SpecItem 的 is_custom 默认 0（平台预设值）；自定义值由 pdd.spec.SpecValue 给 1
    assert spec[0] == {
        "parent_id": 1216,
        "parent_name": "尺寸",
        "spec_id": 0,
        "spec_name": "S",
        "is_custom": 0,
    }


def test_build_body_money_written_in_both_units():
    """金额必须分（整数）+ 元（字符串）双写且对齐。"""
    body = build_body(_draft())
    sku = body["skus"][0]
    assert sku["price"] == 3990 and sku["price_in_yuan"] == "39.9"
    assert sku["multi_price"] == 2990 and sku["multi_price_in_yuan"] == "29.9"
    assert body["market_price"] == 3990
    assert body["market_price_in_yuan"] == "39.9"


def test_build_body_weight_two_levels():
    """商品级 weight 是 kg（float），SKU 级是克（int）。"""
    body = build_body(_draft())
    assert body["weight"] == 0.5
    assert body["skus"][0]["weight"] == 500


def test_build_body_commit_id_is_string():
    body = build_body(_draft(goods_commit_id=207241338050))
    assert body["goods_commit_id"] == "207241338050"


# ─────────────────────────────────────────────── 保存 / 提交 / 克隆


def test_save_body_hits_edit_endpoint():
    fake = FakeClient()
    gc = GoodsCommit(fake)
    body = build_body(_draft())
    gc.save_body(body)
    path, sent = fake.calls[0]
    assert path == "/glide/mms/goodsCommit/action/edit"
    assert sent["goods_id"] == 1034788762015


def test_save_body_rejects_bad_gallery_before_request():
    """本地结构校验要在发请求前拦下——省一次必然 4000000 的往返。"""
    fake = FakeClient()
    gc = GoodsCommit(fake)
    body = build_body(_draft())
    body["gallery"] = ["https://pfs.example/a.jpeg"]   # 字符串数组，非法
    with pytest.raises(CommitError):
        gc.save_body(body)
    assert fake.calls == []


def test_submit_hits_v2_submit():
    fake = FakeClient(
        {"/glide/v2/mms/edit/commit/submit": {"success": True, "result": {"ok": 1}}}
    )
    gc = GoodsCommit(fake)
    result = gc.submit(build_body(_draft()))
    assert result["result"]["ok"] == 1
    assert fake.calls[0][0] == "/glide/v2/mms/edit/commit/submit"


def test_create_goods_parses_ids():
    fake = FakeClient(
        {
            "/glide/v2/mms/edit/commit/create_new": {
                "success": True,
                "result": {"goods_id": 1034788762015, "goods_commit_id": 207241338050},
            }
        }
    )
    created = create_goods(fake)
    assert created.goods_id == 1034788762015
    assert created.goods_commit_id == 207241338050
    assert fake.calls[0] == ("/glide/v2/mms/edit/commit/create_new", {})


def test_copy_commit_passes_source_ids():
    fake = FakeClient(
        {
            "/glide/v2/mms/edit/commit/copyGoodsCommit": {
                "success": True,
                "result": {"goods_id": 1, "goods_commit_id": 2},
            }
        }
    )
    from pdd.publish.commit import copy_commit

    created = copy_commit(fake, 1037161564602, 207726498939)
    path, sent = fake.calls[0]
    assert path == "/glide/v2/mms/edit/commit/copyGoodsCommit"
    assert sent == {"goods_id": 1037161564602, "goods_commit_id": "207726498939"}
    assert created.goods_id == 1 and created.goods_commit_id == 2


def test_copy_commit_requires_ids_in_response():
    fake = FakeClient(
        {"/glide/v2/mms/edit/commit/copyGoodsCommit": {"success": True, "result": {}}}
    )
    from pdd.publish.commit import copy_commit

    with pytest.raises(CommitError):
        copy_commit(fake, 1, 2)


def test_commit_error_hint_present_for_known_codes():
    """已知错误码要给出可操作提示（1000132 / 600123 等）。"""
    from pdd.publish.commit import CommitError as CE

    err = CE("x", code=1000132, body={})
    assert "短标题" in err.hint()
