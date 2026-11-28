"""商品上架步骤单测（responses mock，不打外网）。"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
import responses

from doudian.client import DoudianClient
from doudian.publish.product import (
    ProductApiError,
    ProductPublisher,
    build_description_html,
    build_publish_model,
    build_sku_detail,
    extract_schema_context,
    fen_to_yuan,
    goods_category_from_resolve,
    list_category_property_defs,
    make_publish_id,
    schema_default_values,
    wrap_schema_field,
    yuan_to_fen,
)


def test_make_publish_id():
    assert make_publish_id(186767178, ts_ms=179516070388163) == (
        "186767178179516070388163"
    )


def test_goods_category_from_resolve_and_sku():
    resolved = {
        "category_id": 300,
        "category_leaf_id": 300,
        "path": [
            {"id": 100, "name": "服装", "level": 1},
            {"id": 200, "name": "女装", "level": 2},
            {"id": 300, "name": "连衣裙", "level": 3},
        ],
        "source": "walk",
    }
    gc = goods_category_from_resolve(resolved)
    assert gc["category_leaf_id"] == 300
    assert gc["first_cname"] == "服装"
    sku = build_sku_detail(price="99.00", stock=10)
    assert sku[0]["price"] == "99.00"
    assert sku[0]["stock_info"]["stock_num"] == 10


def test_price_unit_helpers_and_publish_model():
    assert yuan_to_fen("59.00") == 5900
    assert fen_to_yuan(5900) == "59.00"
    model = build_publish_model(
        goods_category={"category_leaf_id": 1, "first_cid": 1, "second_cid": 2, "third_cid": 3},
        title="测试连衣裙",
        pic_urls=["https://example.com/a.jpg"],
        price="99.00",
        stock=5,
        freight_id=471868194,
        main_image_three_to_four_urls=["https://example.com/b34.jpg"],
    )
    # 抓包：每项包在 {value: …}；freight_id 为字符串
    assert model["freight_id"] == {"value": "471868194"}
    assert model["pic"] == {"value": [{"url": "https://example.com/a.jpg"}]}
    assert model["main_image_three_to_four"]["value"][0]["url"].endswith("b34.jpg")
    assert model["sku_detail"]["value"][0]["stock_info"]["stock_num"] == 5
    assert model["sku_detail"]["value"][0]["price"] == "99.00"
    assert wrap_schema_field("x") == {"value": "x"}
    assert build_description_html(["https://a"]).startswith("<p><img")


@responses.activate
def test_resolve_freight_id_explicit_and_from_preview():
    """显式 freight_id；以及 list → previewDetail 回退。"""
    client = DoudianClient(api_base="https://fxg.jinritemai.com")
    client._fx_token = "tok"
    pub = ProductPublisher(client)
    assert pub.resolve_freight_id(471868194) == 471868194

    responses.add(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/list",
        json={"code": 0, "data": [{"product_id": "111"}]},
    )
    responses.add(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/previewDetail",
        json={
            "code": 0,
            "data": {"freight_id": 471868194, "freight_name": "demo"},
        },
    )
    assert pub.resolve_freight_id() == 471868194


@responses.activate
def test_submit_predict_task_ok():
    client = DoudianClient()
    client._fx_token = "tok"
    client.session.cookies.set(
        "ecom_gray_shop_id", "186767178", domain=".jinritemai.com", path="/"
    )
    client.set_risk_params(ms_token="ms", a_bogus="ab")

    def _callback(request):
        assert "msToken=ms" in request.url or "msToken" in request.url
        assert "a_bogus=ab" in request.url or "a_bogus" in request.url
        body = json.loads(request.body.decode("utf-8"))
        assert body["scene"] == 5
        assert body["files"][0]["url"].startswith("https://")
        assert body["publish_id"].startswith("186767178")
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps({"code": 0, "msg": "success", "data": {"ok": 1}}),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/submitPredictTask",
        callback=_callback,
    )

    pub = ProductPublisher(client)
    body = pub.submit_predict_task(
        files=[{"type": "jpg", "url": "https://cdn.example/a.jpg"}]
    )
    assert body["code"] == 0
    assert body["data"]["publish_id"].startswith("186767178")


@responses.activate
def test_submit_predict_task_empty_body_raises():
    client = DoudianClient()
    client._fx_token = "tok"
    responses.add(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/submitPredictTask",
        body=b"",
        status=200,
        content_type="application/json",
    )
    pub = ProductPublisher(client)
    with pytest.raises(ProductApiError, match="空"):
        pub.submit_predict_task(
            files=[{"type": "jpg", "url": "https://cdn.example/a.jpg"}],
            publish_id="1867671781",
        )


def test_parse_get_schema_helpers():
    body = {
        "code": 0,
        "data": {
            "context": {
                "token": "tok1",
                "n_token": "tok1",
                "category_id": "1000005946",
                "shop_id": "1",
                "product_id": "0",
                "biz_identity": "xiaodian",
                "version": "v1",
                "feature": {"session_publish_id": "p"},
                "gray_components": ["huge"],
            },
            "model": {
                "freight_id": {"value": "", "required": True},
                "delivery_delay_day": {"value": "1"},
                "category_properties": {
                    "items": [
                        {
                            "id": "1687",
                            "label": "品牌",
                            "required": True,
                            "additions": {"ui_type": "select"},
                            "options": [
                                {"value_id": "1713502881", "value_name": "哇爱"}
                            ],
                        },
                        {
                            "id": "999",
                            "label": "可选",
                            "required": False,
                            "additions": {"ui_type": "text"},
                            "options": [],
                        },
                    ]
                },
            },
        },
    }
    ctx = extract_schema_context(body)
    assert ctx["token"] == "tok1"
    assert "gray_components" not in ctx
    req = list_category_property_defs(body, required_only=True)
    assert len(req) == 1 and req[0]["id"] == "1687"
    defaults = schema_default_values(body)
    assert defaults["delivery_delay_day"] == "1"
    assert "freight_id" not in defaults  # 空串忽略


@responses.activate
def test_edit_with_schema_ok():
    client = DoudianClient()
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")

    def _callback(request):
        body = json.loads(request.body.decode("utf-8"))
        assert body["product_id"] == "3855244251508113873"
        assert body["check_status"] == 2
        assert "schema" in body
        assert body["schema"]["model"]["title"]["value"].startswith("哇爱")
        assert "check_status=2" in request.url
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps({"code": 0, "data": {"audit_pass": True}}),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/editWithSchema",
        callback=_callback,
    )
    pub = ProductPublisher(client)
    body = pub.edit_with_schema(
        product_id="3855244251508113873",
        model={"title": {"value": "哇爱测试"}},
        category_id="1000005946",
        context={"category_id": "1000005946", "token": "t"},
    )
    assert body["data"]["audit_pass"] is True


@responses.activate
def test_predict_category_n_poll_until_success():
    """AI 推荐类目：对齐抓包 body，running → success 轮询。"""
    client = DoudianClient()
    client._fx_token = "tok"
    client.session.cookies.set(
        "ecom_gray_shop_id", "54172187", domain=".jinritemai.com", path="/"
    )
    client.set_risk_params(ms_token="ms", a_bogus="ab")

    calls = {"n": 0}

    def _callback(request):
        body = json.loads(request.body.decode("utf-8"))
        assert body["scene"] == "predict_by_title_and_img"
        assert body["title"].startswith("哇爱")
        assert body["pic"][0]["url"].startswith("https://")
        assert body["is_auction_or_mass"] is False
        assert body["publish_id"].startswith("54172187")
        assert "name" not in body  # 抓包仅 title
        assert "pics" not in body
        idx = calls["n"]
        calls["n"] += 1
        if idx == 0:
            assert "async_task_id" not in body
            data = {
                "async_task_id": "task-demo",
                "async_task_status": "running",
                "interval": 10,
                "timeout": 5000,
                "candidate_category_details": None,
            }
        else:
            assert body["async_task_id"] == "task-demo"
            data = {
                "async_task_id": "task-demo",
                "async_task_status": "success",
                "interval": 1000,
                "timeout": 32000,
                "candidate_category_details": [
                    {
                        "category_full_name": "服装>内衣裤袜>儿童肚兜/肚围/护脐带",
                        "schema_value": {"category_leaf_id": 1000009587},
                        "third_cid": 1000009587,
                    }
                ],
            }
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps({"code": 0, "data": data}),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/predictCategoryN",
        callback=_callback,
    )
    pub = ProductPublisher(client)
    with patch("doudian.publish.product.time.sleep"):
        body = pub.predict_category_n_until_done(
            title="哇爱婴儿一次性护脐带纱布材质可作为待产包中提前备好的护理用品",
            pic_urls=["https://cdn.example/a.jpg"],
            publish_id="54172187179565623681498",
        )
    assert calls["n"] == 2
    assert body["data"]["async_task_status"] == "success"
    assert (
        body["data"]["candidate_category_details"][0]["schema_value"][
            "category_leaf_id"
        ]
        == 1000009587
    )


@responses.activate
def test_get_bad_word_hint_title():
    """标题敏感词：query _field=title，body key=name。"""
    client = DoudianClient()
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")

    def _callback(request):
        assert "_field=title" in request.url
        body = json.loads(request.body.decode("utf-8"))
        assert body["key"] == "name"
        assert body["title"] == "测试标题商品名称足够长"
        assert body["value"] == "测试标题商品名称足够长"
        assert str(body.get("category_leaf_id")) == "1000005946"
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps({"code": 0, "msg": "", "data": {}}),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/getBadWordHint",
        callback=_callback,
    )
    pub = ProductPublisher(client)
    body = pub.get_bad_word_hint(
        "title",
        category_leaf_id=1000005946,
        title="测试标题商品名称足够长",
    )
    assert body["code"] == 0


@responses.activate
def test_get_bad_word_hint_pic_values():
    """主图检测：_field=pic，key=pics，values 为 url 列表。"""
    client = DoudianClient()
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")

    def _callback(request):
        assert "_field=pic" in request.url
        body = json.loads(request.body.decode("utf-8"))
        assert body["key"] == "pics"
        assert body["values"] == [{"url": "https://cdn.example/a.jpg"}]
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps({"code": 0, "data": {}}),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/getBadWordHint",
        callback=_callback,
    )
    pub = ProductPublisher(client)
    body = pub.get_bad_word_hint(
        "pic",
        category_leaf_id="1",
        values=[{"url": "https://cdn.example/a.jpg"}],
    )
    assert body["code"] == 0


@responses.activate
def test_batch_upload_images_ok(tmp_path):
    """对齐抓包：image[0] + extra.request_source=pc；data 为 URL 字符串数组。"""
    img = tmp_path / "a.jpg"
    img.write_bytes(b"\xff\xd8\xfffakejpeg")

    client = DoudianClient()
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")

    def _callback(request):
        assert "msToken=ms" in request.url or "msToken" in request.url
        body = request.body
        # responses 里 multipart body 可能是 bytes
        raw = body if isinstance(body, (bytes, bytearray)) else str(body).encode()
        assert b"image[0]" in raw or b'name="image[0]"' in raw
        assert b"request_source" in raw
        assert b"pc" in raw
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps(
                {
                    "code": 0,
                    "data": [
                        "https://p3-aio.ecombdimg.com/obj/ecom-shop-material/x.jpg"
                    ],
                }
            ),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/img/batchupload",
        callback=_callback,
    )
    pub = ProductPublisher(client)
    body = pub.batch_upload_images(img)
    assert body["urls"] == [
        "https://p3-aio.ecombdimg.com/obj/ecom-shop-material/x.jpg"
    ]


@responses.activate
def test_batch_upload_images_one_by_one(tmp_path, monkeypatch):
    """默认一张一张上传，合并 urls；张间会 sleep。"""
    monkeypatch.setenv("DOUDIAN_UPLOAD_INTERVAL_MIN_SEC", "0")
    monkeypatch.setenv("DOUDIAN_UPLOAD_INTERVAL_MAX_SEC", "0")
    imgs = []
    for i in range(3):
        p = tmp_path / f"{i:02d}.jpg"
        p.write_bytes(b"\xff\xd8\xfffakejpeg")
        imgs.append(p)

    client = DoudianClient()
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")

    call_n = {"n": 0}

    def _callback(request):
        idx = call_n["n"]
        call_n["n"] += 1
        # 默认 batch_size=1 → 每次只带 image[0]
        raw = request.body
        raw_b = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode()
        assert b"image[0]" in raw_b or b'name="image[0]"' in raw_b
        assert b"image[1]" not in raw_b and b'name="image[1]"' not in raw_b
        url = f"https://p3-aio.ecombdimg.com/obj/ecom-shop-material/{idx}.jpg"
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps({"code": 0, "data": [url]}),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/img/batchupload",
        callback=_callback,
    )
    pub = ProductPublisher(client)
    with patch("doudian.publish.product.time.sleep") as sleep:
        body = pub.batch_upload_images(imgs)
    assert call_n["n"] == 3
    assert body.get("batch_count") == 3
    assert len(body["urls"]) == 3
    # 最后一张不 sleep；前两张后各一次（间隔为 0 时仍调用）
    assert sleep.call_count == 0  # min=max=0 → _sleep 直接 return


@responses.activate
def test_batch_upload_images_auto_chunk_explicit(tmp_path, monkeypatch):
    """显式 batch_size=10 时仍可分批合并 urls。"""
    monkeypatch.setenv("DOUDIAN_UPLOAD_INTERVAL_MIN_SEC", "0")
    monkeypatch.setenv("DOUDIAN_UPLOAD_INTERVAL_MAX_SEC", "0")
    imgs = []
    for i in range(12):
        p = tmp_path / f"{i:02d}.jpg"
        p.write_bytes(b"\xff\xd8\xfffakejpeg")
        imgs.append(p)

    client = DoudianClient()
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")

    # 两次调用期望：10 + 2
    expected_sizes = [10, 2]
    call_n = {"n": 0}

    def _callback(request):
        idx = call_n["n"]
        call_n["n"] += 1
        n = expected_sizes[idx]
        urls = [
            f"https://p3-aio.ecombdimg.com/obj/ecom-shop-material/{idx}-{j}.jpg"
            for j in range(n)
        ]
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps({"code": 0, "data": urls}),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/img/batchupload",
        callback=_callback,
    )
    pub = ProductPublisher(client)
    body = pub.batch_upload_images(imgs, batch_size=10)
    assert call_n["n"] == 2
    assert body.get("batch_count") == 2
    assert len(body["urls"]) == 12

@responses.activate
def test_refetch_schema_freight_template_options_load():
    """同步 refetchSchema：freight_template_options_load。"""
    client = DoudianClient(api_base="https://fxg.jinritemai.com")
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")
    pub = ProductPublisher(client)

    def _callback(request):
        assert "action=freight_template_options_load" in request.url
        body = json.loads(request.body.decode("utf-8"))
        assert body["context"]["category_id"] == "1000005950"
        assert "freight_id" in body["model"]
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps(
                {
                    "code": 0,
                    "data": {
                        "model": {
                            "freight_id": {
                                "options": [
                                    {
                                        "label": "【包邮模版】何云天20231026",
                                        "value": "52287938",
                                    },
                                    {"label": "包邮", "value": "0"},
                                ],
                                "value": "52287938",
                            }
                        }
                    },
                }
            ),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/refetchSchema",
        callback=_callback,
    )
    body = pub.refetch_schema(
        action="freight_template_options_load",
        context={"category_id": "1000005950", "feature": {}},
        model={"freight_id": {"value": ""}, "title": {"value": "t"}},
    )
    assert body["code"] == 0
    assert body["data"]["model"]["freight_id"]["value"] == "52287938"

@responses.activate
def test_get_freight_template_list_ok():
    client = DoudianClient(api_base="https://fxg.jinritemai.com")
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")
    pub = ProductPublisher(client)

    def _callback(request):
        assert "_a=1" in request.url
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps(
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "id": 52287938,
                                "template_name": "【包邮模版】何云天20231026",
                            }
                        ]
                    },
                }
            ),
        )

    responses.add_callback(
        responses.GET,
        "https://fxg.jinritemai.com/freight/template/getFreightTemplateList",
        callback=_callback,
    )
    body = pub.get_freight_template_list()
    assert body["data"]["list"][0]["id"] == 52287938
