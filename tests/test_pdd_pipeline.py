"""编排层（pdd.publish.pipeline）：价格三档、详情图 HTML、短标题兜底。

这些规则都是真机 submit 报错逼出来的，所以用单测钉住：

- 「规格拼单价格需大于0」→ multi_price 必须 > 0
- 「规格单买价格需要比拼单价格高至少一元」→ price ≥ multi_price + 100
- 「规格单买价格必须小于参考价」→ market_price > price
- 「商品详情图数量必须在1-100张之间」→ goods_desc 里要有 <img>
- 「1000132 素材中心短标题」→ submit 前自动补 type=4
"""

from __future__ import annotations

import pytest

from pdd.publish import pipeline as P
from pdd.spec import SpecName


TASK = {
    "商品标题": "哇爱婴儿布尿裤 可洗透气 新生儿训练裤",
    "产品短标题": "婴儿布尿裤可洗透气",
    "cat_id": 19301,
    "cat_ids": [19298, 19299, 19301, 0],
    "售价": 2990,
    "市场价": 3990,
    "库存": 100,
    "重量克": 500,
    "主图": ["https://img.pddpic.com/a.jpeg"],
    "详情图": ["https://img.pddpic.com/b.jpeg"],
}


# ────────────────────────────────────────────── 短标题规整


def test_normalize_tiny_name_keeps_valid():
    assert P._normalize_tiny_name("婴儿布尿裤可洗透气", "标题") == "婴儿布尿裤可洗透气"


def test_normalize_tiny_name_falls_back_to_title():
    title = "哇爱婴儿布尿裤 可洗透气 新生儿训练裤"
    got = P._normalize_tiny_name("布尿裤", title)
    # 不合规的短标题取标题前 20 字（标题不足 20 时整段用）
    assert got == title[:20]
    assert 8 <= len(got) <= 20


def test_normalize_tiny_name_raises_when_too_short():
    with pytest.raises(P.PublishError):
        P._normalize_tiny_name("短", "也很短")


# ────────────────────────────────────────────── 价格三档


def test_build_skus_three_tiers_from_original_price():
    """原价 29.90 元 → 拼单价 ×2、单买价 ×4（参考价 ×8 在 draft 上验证）。"""
    sku = P._build_skus(TASK)[0]
    assert sku.multi_price == 5980          # 29.90 × 2
    assert sku.price == 11960               # 29.90 × 4
    assert sku.price >= sku.multi_price + 100


def test_price_multipliers_can_be_overridden():
    """``价格倍数`` 可覆盖默认 2/4/8（列表或字典两种写法）。"""
    sku = P._build_skus(dict(TASK, 价格倍数=[1, 2, 4]))[0]
    assert (sku.multi_price, sku.price) == (2990, 5980)
    sku = P._build_skus(dict(TASK, 价格倍数={"拼单": 3, "单买": 5, "参考": 9}))[0]
    assert (sku.multi_price, sku.price) == (8970, 14950)


def test_tiny_price_still_satisfies_platform_rules():
    """原价很小的时候也要满足「单买 ≥ 拼单 + 1 元」「参考价 > 单买价」。"""
    multi, single, market = P._price_tiers(30, {})
    assert (multi, single, market) == (60, 160, 260)


def test_build_skus_passthrough_explicit_skus():
    task = dict(TASK, skus=[{"price": 3990, "multi_price": 2990, "quantity": 5, "weight": 300}])
    sku = P._build_skus(task)[0]
    assert (sku.price, sku.multi_price, sku.quantity, sku.weight) == (3990, 2990, 5, 300)


def test_market_price_is_eight_times_original():
    draft = P.build_draft_from_task_params(TASK, goods_id=1, goods_commit_id="2")
    assert draft.market_price == 2990 * 8
    assert draft.market_price > draft.skus[0].price


def test_market_price_explicit_wins_when_higher():
    task = dict(TASK, 市场价=99999)
    draft = P.build_draft_from_task_params(task, goods_id=1, goods_commit_id="2")
    assert draft.market_price == 99999


# ────────────────────────────────────────────── 详情图


def test_detail_images_go_into_gallery_as_type2():
    """详情图必须进 ``gallery`` 且 type=2（2026-12-02 真机验证的唯一可行写法）。

    往 goods_desc 写 <img>、往 detail_gallery 写数组都被服务端忽略，
    submit 仍报「商品详情图数量必须在1-100张之间」。
    """
    draft = P.build_draft_from_task_params(TASK, goods_id=1, goods_commit_id="2")
    types = [(g.type, g.url.rsplit("/", 1)[-1]) for g in draft.gallery]
    assert (2, "b.jpeg") in types
    # 主图第一张也要在 gallery 里（轮播图 1~20 张，漏了就报轮播图数量错误）
    assert (1, "a.jpeg") in types
    # goods_desc 是纯文本商品描述，不是详情图容器
    assert "<img" not in draft.goods_desc


def test_main_and_detail_images_are_separated():
    task = dict(
        TASK,
        主图=["https://img.pddpic.com/a.jpeg", "https://img.pddpic.com/a2.jpeg"],
        详情图=["https://img.pddpic.com/d1.jpeg", "https://img.pddpic.com/d2.jpeg"],
    )
    draft = P.build_draft_from_task_params(task, goods_id=1, goods_commit_id="2")
    main = [g.url.rsplit("/", 1)[-1] for g in draft.gallery if g.type == 1]
    detail = [g.url.rsplit("/", 1)[-1] for g in draft.gallery if g.type == 2]
    assert main == ["a.jpeg", "a2.jpeg"]
    assert detail == ["d1.jpeg", "d2.jpeg"]
    assert draft.image_url.endswith("a.jpeg")


def test_uploaded_detail_images_take_priority():
    draft = P.build_draft_from_task_params(
        TASK,
        goods_id=1,
        goods_commit_id="2",
        image_urls=["https://img.pddpic.com/main.jpeg", "https://img.pddpic.com/up1.jpeg"],
    )
    detail = [g.url.rsplit("/", 1)[-1] for g in draft.gallery if g.type == 2]
    assert detail == ["up1.jpeg"]



# ────────────────────────────────────────────── 多 SKU 接入


def test_multi_sku_not_built_without_client():
    task = dict(TASK, **{"规格参数1-名称": "尺寸", "规格参数1-选择": "S,M"})
    draft = P.build_draft_from_task_params(task, goods_id=1, goods_commit_id="2")
    assert len(draft.skus) == 1              # 没 client 就保持单 SKU


def test_multi_sku_built_with_client(monkeypatch: pytest.MonkeyPatch):
    names = [SpecName(id=1216, name="尺寸")]
    monkeypatch.setattr("pdd.spec.list_spec_names", lambda cli, cat: names)
    task = dict(TASK, **{"规格参数1-名称": "尺寸", "规格参数1-选择": "S,M"})
    draft = P.build_draft_from_task_params(
        task, goods_id=1, goods_commit_id="2", client=object()
    )
    assert len(draft.skus) == 2
    assert all(sku.spec for sku in draft.skus)
    # 库存均分（100 / 2）
    assert sum(s.quantity for s in draft.skus) == 100


# ────────────────────────────────────────── 短标题自动补齐


class FakeMaterialClient:
    def __init__(self, existing: list | None = None) -> None:
        self.existing = existing or []
        self.writes: list[str] = []

    def api_post(self, path, *, json_body=None, **kw):  # noqa: ANN001
        return {"success": True, "result": []}


def test_ensure_short_title_skips_when_exists(monkeypatch: pytest.MonkeyPatch):
    from pdd.material import MaterialCenterItem

    item = MaterialCenterItem(goods_id=1, type_=4, content="婴儿布尿裤可洗透气")
    monkeypatch.setattr("pdd.material.query_materials", lambda cli, **kw: (1, [item]))
    report: dict = {}
    got = P._ensure_short_title(FakeMaterialClient(), 1, "婴儿布尿裤可洗透气", report)
    assert got == "婴儿布尿裤可洗透气"
    assert any(s.get("step") == "short_title" and s.get("exists") for s in report["steps"])


def test_ensure_short_title_writes_when_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("pdd.material.query_materials", lambda cli, **kw: (0, []))
    written: dict = {}

    def fake_set(cli, goods_id, title, **kw):  # noqa: ANN001
        written["title"] = title
        return {"success": True, "result": 123}

    monkeypatch.setattr("pdd.material.set_short_title", fake_set)
    report: dict = {}
    got = P._ensure_short_title(FakeMaterialClient(), 1, "婴儿布尿裤可洗透气", report)
    assert got == "婴儿布尿裤可洗透气"
    assert written["title"] == "婴儿布尿裤可洗透气"
    assert any(s.get("step") == "short_title" and s.get("ok") for s in report["steps"])


def test_ensure_short_title_never_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("pdd.material.query_materials", lambda cli, **kw: (0, []))

    def boom(*a, **kw):  # noqa: ANN002, ANN003
        raise RuntimeError("40002 操作太过频繁")

    monkeypatch.setattr("pdd.material.set_short_title", boom)
    monkeypatch.setattr("pdd.publish.pipeline.time.sleep", lambda s: None)
    report: dict = {}
    got = P._ensure_short_title(FakeMaterialClient(), 1, "婴儿布尿裤可洗透气", report)
    assert got is None                      # 不抛异常，交给 submit 报更准确的原因
    assert any(s.get("step") == "short_title" and s.get("ok") is False for s in report["steps"])


# ────────────────────────────────────── 克隆路径（2026-12-02 打通）

class FakeCloneCommit:
    """替身：记录 clone / update / submit 的调用与入参。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def submit(self, body):
        self.calls.append(("submit", dict(body)))
        return {"success": True, "result": {"ok": 1}}


def _patch_commit_module(monkeypatch: pytest.MonkeyPatch, fake: FakeCloneCommit):
    import pdd.publish.commit as commit_mod

    class Created:
        goods_id = 900001
        goods_commit_id = 800002
        goods_sn = None

    monkeypatch.setattr(commit_mod, "copy_commit", lambda cli, gid, cid=None: Created())

    def fake_update(cli, *, goods_id, goods_commit_id, cat_id, goods_name=None, extra=None):
        fake.calls.append(
            ("update", {"goods_id": goods_id, "cat_id": cat_id, "goods_name": goods_name, "extra": extra})
        )
        return {"success": True, "result": True}

    monkeypatch.setattr(commit_mod, "update_commit_info", fake_update)
    monkeypatch.setattr(commit_mod, "GoodsCommit", lambda cli: fake)


def test_publish_by_clone_three_steps(monkeypatch: pytest.MonkeyPatch):
    fake = FakeCloneCommit()
    _patch_commit_module(monkeypatch, fake)

    opts = P.PublishOptions(do_submit=True, verify=False, clone_from=1037161564602)
    report = P.publish_by_clone(TASK, options=opts, client=object())

    assert report["ok"] is True
    assert report["goods_id"] == 900001
    assert report["submitted"] is True

    steps = [s["step"] for s in report["steps"]]
    assert steps[:3] == ["copy_goods_commit", "update_commit_info", "submit"]

    # 关键：submit 只传两个 ID（不传 157 字段，才不会覆盖克隆体自带的详情图）
    name, body = fake.calls[-1]
    assert name == "submit"
    assert set(body) == {"goods_id", "goods_commit_id"}

    # 部分更新带上价格三档：group_price = 原价×2，单买价在 skus 里（原价×4）
    update = next(c for c in fake.calls if c[0] == "update")[1]
    assert update["extra"]["market_price"] == 2990 * 8
    assert update["extra"]["groups"]["group_price"] == 2990 * 2
    assert update["extra"]["skus"][0]["price"] == 2990 * 4
    assert update["goods_name"] == TASK["商品标题"]


def test_publish_by_clone_requires_source(monkeypatch: pytest.MonkeyPatch):
    with pytest.raises(P.PublishError):
        P.publish_by_clone(TASK, options=P.PublishOptions(verify=False), client=object())


def test_publish_by_clone_requires_cat_id(monkeypatch: pytest.MonkeyPatch):
    fake = FakeCloneCommit()
    _patch_commit_module(monkeypatch, fake)
    task = {k: v for k, v in TASK.items() if k not in ("cat_id", "cat_ids")}
    with pytest.raises(P.PublishError):
        P.publish_by_clone(task, options=P.PublishOptions(clone_from=1, verify=False), client=object())

