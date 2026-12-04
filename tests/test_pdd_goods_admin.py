"""商品管理（pdd.goods_admin）：纯本地逻辑 + fake client（不打外网）。

覆盖点
------
- 列表/提交单响应解析（价格分转元、状态文案）
- 上下架请求体的字段名（vodka 系列是驼峰 goodsId / goodsIds）
- 批量接口空入参的前置报错
- 需要 anti-content 的通道会先去要凭证
"""

from __future__ import annotations

import pytest

from pdd import goods_admin as ga


class FakeClient:
    """记录调用并返回预置响应的假客户端，避免测试打真实接口。"""

    def __init__(self, responses: dict[str, dict] | None = None) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self._responses = responses or {}
        self.anti_calls = 0

    def ensure_anti(self, *args, **kwargs):  # noqa: ANN002, ANN003
        self.anti_calls += 1
        return object()

    def api_post(self, path: str, *, json_body=None, **kwargs):  # noqa: ANN001
        self.calls.append(("POST", path, json_body or {}))
        return self._responses.get(path, {"success": True, "error_code": 1000000, "result": True})

    def api_get(self, path: str, *, params=None, **kwargs):  # noqa: ANN001
        self.calls.append(("GET", path, params or {}))
        return self._responses.get(path, {"success": True, "error_code": 1000000, "result": None})


def test_goods_item_parses_prices_and_flags():
    item = ga.GoodsItem.from_api(
        {
            "id": 1037159690695,
            "goods_name": "哇爱米糊瓶",
            "goods_sn": "SN1",
            "cat_id": 14879,
            "cat_name": "餐具",
            "quantity": 1000,
            "is_onsale": True,
            "hd_thumb_url": "https://img/x.jpeg",
            "sku_price": [3980, 23200],
            "sku_group_price": [7960, 12000],
        }
    )
    assert item.goods_id == 1037159690695
    assert item.price_min_yuan == 39.8          # 分 → 元
    assert item.group_price_min_yuan == 79.6
    assert item.quantity == 1000
    assert item.is_onsale is True


def test_goods_item_tolerates_missing_prices():
    item = ga.GoodsItem.from_api({"id": 1})
    assert item.price_min_yuan is None
    assert item.group_price_min_yuan is None


def test_commit_item_status_text():
    assert ga.CommitItem.from_api({"goods_id": 1, "id": 2, "check_status": 0}).status_text == "待审核"
    assert ga.CommitItem.from_api({"goods_id": 1, "id": 2, "check_status": 2}).status_text == "审核驳回"


def test_list_goods_requires_anti_and_parses_page():
    fake = FakeClient(
        {
            ga.GOODS_LIST_PATH: {
                "success": True,
                "result": {
                    "total": 2048,
                    "sessionId": "s-1",
                    "goods_list": [{"id": 11, "goods_name": "A", "sku_price": [1990]}],
                },
            }
        }
    )
    page = ga.list_goods(fake, page=2, size=5, is_onsale=1, sold_out=0)
    assert fake.anti_calls == 1
    assert page.total == 2048
    assert page.session_id == "s-1"
    assert page.items[0].price_min_yuan == 19.9
    _, path, body = fake.calls[0]
    assert path == ga.GOODS_LIST_PATH
    assert body["page"] == 2 and body["size"] == 5
    assert body["is_onsale"] == 1 and body["sold_out"] == 0


def test_list_goods_skips_filters_when_none():
    fake = FakeClient({ga.GOODS_LIST_PATH: {"success": True, "result": {"goods_list": []}}})
    ga.list_goods(fake, is_onsale=None, sold_out=None)
    _, _, body = fake.calls[0]
    assert "is_onsale" not in body and "sold_out" not in body


def test_list_commits_uses_start_length_and_no_anti():
    fake = FakeClient(
        {
            ga.COMMIT_LIST_PATH: {
                "success": True,
                "result": {"total": 2, "list": [{"goods_id": 5, "id": 6, "check_status": 0}]},
            }
        }
    )
    items = ga.list_commits(fake, start=10, length=20)
    assert fake.anti_calls == 0                 # 这条通道不需要 anti-content
    assert items[0].goods_commit_id == 6
    _, path, body = fake.calls[0]
    assert path == ga.COMMIT_LIST_PATH
    assert body == {"start": 10, "length": 20}


def test_can_edit_zero_means_editable():
    fake = FakeClient({ga.CAN_EDIT_PATH: {"success": True, "result": 0}})
    assert ga.can_edit(fake, 123) is True

    fake2 = FakeClient({ga.CAN_EDIT_PATH: {"success": True, "result": 7}})
    assert ga.can_edit(fake2, 123) is False


def test_onsale_sends_camel_case_goods_id():
    fake = FakeClient()
    result = ga.onsale(fake, 1037)
    assert result["ok"] is True
    paths = [c[1] for c in fake.calls]
    # 先过风控确认，再真正上架
    assert paths[0] == ga.ANTI_RISK_VERIFY_PATH
    assert paths[-1] == ga.ON_SALE_PATH
    _, _, body = fake.calls[-1]
    assert body == {"goodsId": 1037}


def test_onsale_skips_risk_verify_when_disabled():
    fake = FakeClient()
    ga.onsale(fake, 1, verify_risk=False)
    assert [c[1] for c in fake.calls] == [ga.ON_SALE_PATH]


def test_offsale_sends_camel_case_goods_id():
    fake = FakeClient()
    ga.offsale(fake, 42)
    _, path, body = fake.calls[-1]
    assert path == ga.OFF_SALE_PATH
    assert body == {"goodsId": 42}


def test_batch_onsale_casts_ids_to_int():
    fake = FakeClient()
    ga.batch_onsale(fake, ["1037", "1038"])
    _, _, body = fake.calls[-1]
    assert body == {"goodsIds": [1037, 1038]}


def test_batch_requires_ids():
    with pytest.raises(ga.GoodsAdminError):
        ga.batch_onsale(FakeClient(), [])
    with pytest.raises(ga.GoodsAdminError):
        ga.batch_offsale(FakeClient(), [])


def test_adjust_price_body_in_cents():
    fake = FakeClient(
        {ga.ADJUST_PRICE_PATH: {"success": True, "result": {"goods_commit_id": "999"}}}
    )
    out = ga.adjust_price(fake, 77, price=2990, group_price=3990)
    assert out["goods_commit_id"] == "999"
    _, _, body = fake.calls[0]
    assert body["goods_id"] == 77
    assert body["price"] == 2990
    assert body["price_in_yuan"] == "29.90"
    assert body["need_delete_goods_commit"] is True


def test_adjust_price_raw_body_passthrough():
    fake = FakeClient()
    ga.adjust_price(fake, 1, raw_body={"custom": 1})
    _, _, body = fake.calls[0]
    assert body == {"custom": 1}


def test_require_anti_wraps_missing():
    """没开 Chrome 时给出可操作的提示，而不是把 playwright 的原始错误甩给用户。"""

    class NoAntiClient(FakeClient):
        def ensure_anti(self, *args, **kwargs):  # noqa: ANN002, ANN003
            from pdd.anti_content import AntiContentMissing

            raise AntiContentMissing("CDP 连不上")

    with pytest.raises(Exception) as exc:
        ga.list_goods(NoAntiClient())
    assert "anti capture" in str(exc.value)
