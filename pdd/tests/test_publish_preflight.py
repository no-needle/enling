"""用本地素材和接口替身验证下载后的检查顺序、停止条件与飞书回写。"""

# Path 从上传清单提取本地文件名，核对图床 URL 与 SKU 的最终对应关系。
from pathlib import Path
# SimpleNamespace 用来提供有指定字段的草稿回执和飞书加载器，不依赖在线账号。
from types import SimpleNamespace

# Pillow 生成合规的本地主图，使真实的轮播和详情图处理流程可以离线运行。
from PIL import Image
# pytest 的临时目录、参数化和 monkeypatch 让每个用例独立重放一次上架。
import pytest

from apps import pdd_publish
from pdd import attr, queue, spec
from pdd.publish import auto_run, feishu, pipeline


@pytest.fixture
def order(tmp_path, monkeypatch):
    """从真实应用入口执行到上传前，任何意外的上传都让用例失败。"""
    events = []
    writes = []
    for folder in ("主图", "规格图"):
        (tmp_path / folder).mkdir()
    Image.new("RGB", (800, 800)).save(tmp_path / "主图" / "01.jpg")
    task = {
        "记录id": "recTest", "素材附件": [{}], "cat_id": 3, "cat_ids": [1, 2, 3, 0],
        "属性模版表": "测试表", "属性模版名称": [{"text": "棉织品"}],
        "上架属性": {"材质": "棉", "自动编号": 5, "属性模版名称": "棉织品", "未填列": ""},
        "规格模板_list": {
            "一": {"规格参数1-名称": "颜色", "规格参数1-选择": "红", "规格参数2-名称": "尺寸", "规格参数2-选择": "L"},
            "二": {"规格参数1-名称": "颜色", "规格参数1-选择": "蓝", "规格参数2-名称": "尺寸", "规格参数2-选择": "M"},
        },
    }
    payload = {"task_param": task, "shop": "测试店", "report_path": tmp_path / "report.json"}
    loader = SimpleNamespace(
        load_attr_template=lambda fields: events.append("飞书") or {"棉织品": {"材质": "棉"}},
        update_publish_status=lambda rid, **fields: writes.append((rid, fields)),
    )
    monkeypatch.setattr(pdd_publish, "ensure_run_log", lambda *_: None)
    monkeypatch.setattr(pdd_publish, "PddClient", lambda **kw: object())
    monkeypatch.setattr(auto_run, "_prepare_client", lambda *_: object())
    monkeypatch.setattr(feishu, "prepare_images", lambda *a, **kw: events.append("下载") or tmp_path)
    monkeypatch.setattr(feishu, "build_loader", lambda **kw: loader)
    monkeypatch.setattr(pipeline, "create_goods", lambda cli: events.append("建壳") or SimpleNamespace(
        goods_id=10, goods_commit_id="11"))
    monkeypatch.setattr(attr, "fetch_template", lambda cli, **kw: events.append("平台") or {
        "id": 1, "modules": [{"id": 1, "propertys": [{"name_alias": "材质"}]}],
    })
    monkeypatch.setattr(pipeline, "resolve_image_urls", lambda *a, **kw: pytest.fail("校验失败仍上传"))
    return SimpleNamespace(task=task, payload=payload, events=events, writes=writes, loader=loader,
                           folder=tmp_path / "规格图")


def _failure(order, reason):
    """用真实回写逻辑检查备注，避免任务日志有原因、飞书却只有通用错误。"""
    result = pdd_publish.run(order.payload)
    assert not result["ok"] and reason in result["report"]["block"][0]
    [(rid, fields)] = order.writes
    assert rid == "recTest" and fields["status"] == "数据异常"
    assert not fields["product_id"] and not fields["product_link"]
    assert reason in fields["remark"]


@pytest.mark.parametrize("files", [[], ["红-L.jpg", "浅蓝-M.jpg", "红L.png"]])
def test_missing_image_stops_before_feishu_lookup(order, files):
    for name in files:
        (order.folder / name).touch()
    _failure(order, "蓝-M")
    assert order.events == ["下载"]


def test_missing_feishu_template_stops_before_draft(order):
    for name in ("蓝-M.jpg", "红-L.png", "备用.jpg"):
        (order.folder / name).touch()
    order.task["属性模版名称"] = "查无此模版"
    _failure(order, "查无此模版")
    assert order.events == ["下载", "飞书"]


def test_missing_platform_fields_stop_before_upload(order):
    for name in ("蓝-M.jpg", "红-L.png", "备用.jpg"):
        (order.folder / name).touch()
    order.task["上架属性"].update({f"未知字段{i}": "有值" for i in range(42)})
    _failure(order, "未知字段41")
    assert order.events == ["下载", "飞书", "建壳", "平台"]
    assert "未知字段0" in order.writes[0][1]["remark"]


def test_template_request_failed_is_not_a_missing_field(order, monkeypatch):
    del order.task["规格模板_list"]

    def unavailable(*args, **kwargs):
        raise TimeoutError("不应写入备注的原始内容")

    monkeypatch.setattr(attr, "fetch_template", unavailable)
    _failure(order, "拼多多属性模板读取失败")
    assert "原始内容" not in order.writes[0][1]["remark"]


def test_valid_input_keeps_real_combinations_only(order, monkeypatch):
    for name in ("蓝-M.jpg", "红-L.png", "备用.jpg"):
        (order.folder / name).touch()
    order.payload.update(goods_id=10, goods_commit_id="11")

    # 到达上传边界即停止，避免后续调用真实图床和商品接口。
    def stop(images, **kwargs):
        order.events.append("上传")
        assert not any("备用" in p for p in images)
        raise pipeline.PublishError("测试停止")
    monkeypatch.setattr(pipeline, "resolve_image_urls", stop)
    result = pdd_publish.run(order.payload)
    assert "测试停止" in result["report"]["error"]
    assert order.events == ["下载", "飞书", "平台", "上传"]


@pytest.mark.parametrize("source", ["目录", "混合清单", "混合目录"])
@pytest.mark.parametrize("enabled", [None, "0", "1"])
def test_matched_images_and_template_reach_saved_draft_once(order, monkeypatch, source, enabled):
    """规格排序与文件排序不同，且有富文本模版名和额外图片时，检查最终 edit 请求。"""
    for name in ("蓝-M.jpg", "红-L.png", "备用.jpg"):
        (order.folder / name).touch()
    bound_url = "https://example.invalid/already-bound.jpg"
    if source != "目录":
        order.task["规格模板_list"]["一"]["规格图"] = bound_url
        (order.folder / "红-L.png").unlink()
    if source == "混合清单":
        del order.task["素材附件"]
        order.task.update(主图=["https://example.invalid/main.jpg"], 规格图=[str(order.folder / "蓝-M.jpg")])
    order.task.update(售价元=12, cost_template_id=5)
    order.payload.update(do_submit=False, update_feishu=False)
    saved = []
    urls = {}

    def upload(paths, **kwargs):
        order.events.append("上传")
        result = []
        for index, path in enumerate(paths):
            url = f"https://example.invalid/{index}.jpg"
            urls[Path(path).name] = url
            result.append(url)
        return result

    monkeypatch.setenv("PDD_DETAIL_VIA_DECORATION", "0")
    if enabled is None:
        monkeypatch.delenv("PDD_FILE_ID_ENABLED", raising=False)
    else:
        monkeypatch.setenv("PDD_FILE_ID_ENABLED", enabled)
    monkeypatch.setenv("PDD_FILE_ID_CONCURRENCY", "2" if enabled == "0" else "1")
    monkeypatch.setattr(pipeline, "FileIdRegistrationJob", lambda *a: pytest.fail("不应启动登记池"))
    monkeypatch.setattr(pipeline, "resolve_image_urls", upload)
    registered = []
    monkeypatch.setattr(pipeline.PddGalerie, "create_file_id", lambda _, url: registered.append(url) or 7)
    if source == "混合清单":
        order.task["详情图"] = ["https://example.invalid/d1.jpg", "https://example.invalid/d2.jpg"]
    monkeypatch.setattr(spec, "list_spec_names", lambda *_: [spec.SpecName(1, "颜色"), spec.SpecName(2, "尺寸")])
    monkeypatch.setattr(spec, "register_spec_group", lambda *a, **kw: 8)
    monkeypatch.setattr(pipeline.GoodsCommit, "save_body", lambda _, body: saved.append(body) or {"result": True})
    result = pdd_publish.run(order.payload)
    assert result["ok"], result["report"].get("error")
    expected = [] if source == "混合清单" else ["下载"]
    assert order.events == expected + ["飞书", "建壳", "平台", "上传"]
    assert "备用.jpg" not in urls
    [body] = saved
    if source == "混合清单":
        expected_urls = [urls["d1.jpg"], urls["d2.jpg"]]
        assert registered == (expected_urls if enabled == "1" else [])
        assert [item for item in body["gallery"] if item["type"] == 2] == [
            {"url": url, "type": 2, "file_id": 7 if enabled == "1" else None} for url in expected_urls
        ]
        if enabled != "1":
            step = next(s for s in result["report"]["steps"] if s["step"] == "file_id_registration")
            assert step["skipped"] and step["requested"] == 0 and step["detail_count"] == 2
    first = urls["红-L.png"] if source == "目录" else bound_url
    assert [sku["thumb_url"] for sku in body["skus"]] == [first, urls["蓝-M.jpg"]]
    assert body["propertys_tid"] == 1
    assert not order.writes


def test_one_file_cannot_cover_two_specs():
    with pytest.raises(pipeline.PublishError, match="A-B"):
        pipeline._spec_image_indices(["A-B", "AB"], ["AB.jpg", "AB.jpg"])
    with pytest.raises(pipeline.PublishError, match="1-4片"):
        pipeline._spec_image_indices(["1-4片"], ["14片.jpg"])
    assert pipeline._spec_image_indices(["4片", "14片"], ["14片.jpg", "4片.jpg"]) == [1, 0]


def test_use_parameter_value_instead_of_row_key_or_label(order):
    """规格参数的选择值才是文件名，行键与参数名称都不能当作替代。"""
    order.task["规格模板_list"] = {"一": {"规格参数1-名称": "颜色", "规格参数1-选择": "红色"}}
    for name in ("一.jpg", "颜色.jpg", "红 色.jpg"):
        (order.folder / name).touch()
    _failure(order, "红色")


@pytest.mark.parametrize("preview", [True, False])
def test_missing_direct_image_is_checked_in_both_modes(order, preview):
    del order.task["素材附件"]
    order.task.update(主图=["https://example.invalid/main.jpg"], 规格图=["https://example.invalid/红-L.jpg"])
    order.payload.update(dry_run=preview)
    result = pdd_publish.run(order.payload)
    assert not result["ok"] and "蓝-M" in result["report"]["error"]
    assert not order.events
    assert len(order.writes) == (0 if preview else 1)


@pytest.mark.parametrize("source", ["资料文件夹地址", "asset_root", "直接清单"])
def test_preview_keeps_bound_url_and_only_selects_missing_spec(order, monkeypatch, source):
    """预览使用本地已有的蓝色图，忽略多余图，红色图沿用已绑定的 URL。"""
    del order.task["素材附件"]
    bound_url = "https://example.invalid/remote.jpg"
    order.task["规格模板_list"]["一"]["规格图"] = bound_url
    paths = [order.folder / name for name in ("蓝-M.png", "多余.png")]
    for path in paths:
        path.touch()
    if source == "直接清单":
        order.task.update(主图=["https://example.invalid/main.jpg"], 规格图=list(map(str, paths)))
    else:
        order.task[source] = str(order.folder.parent)
    order.payload["dry_run"] = True
    previews = []
    monkeypatch.setattr(auto_run, "_dump_body", lambda task, *_: previews.append(task) or {})
    result = pdd_publish.run(order.payload)
    assert result["ok"], result["report"].get("error")
    [preview] = previews
    assert preview["规格图"] == [str(paths[0])]
    assert preview["规格模板_list"]["一"]["规格图"] == bound_url
    assert order.events == ["飞书"] and not order.writes


def test_bound_image_cannot_cover_another_row(order):
    del order.task["素材附件"]
    url = "https://example.invalid/蓝-M.jpg"
    order.task["规格模板_list"]["一"]["规格图"] = url
    order.task.update(主图=["https://example.invalid/main.jpg"], 规格图=[url, url])
    _failure(order, "蓝-M")
    assert "红-L" not in order.writes[0][1]["remark"]


def test_dry_run_neither_creates_draft_nor_writes_feishu(order):
    order.payload.update(dry_run=True)
    result = pdd_publish.run(order.payload)
    assert not result["ok"] and "蓝-M" in result["report"]["error"]
    assert order.events == ["下载"] and not order.writes


def test_legacy_queue_writes_reason_before_failed_ack(order, monkeypatch):
    """队列异常分支只会 ack，预检失败必须走正常的报告回写路径。"""
    acknowledgements = []
    hub = SimpleNamespace(
        take_task=lambda *a, **kw: {"task_id": "one", "record_id": "recTest", "run_id": "run"},
        renew_product_lease=lambda *_: {"renewed": True, "leased_until": "2099-01-01T00:00:00Z"},
        ack_task=lambda task, **kw: acknowledgements.append((len(order.writes), kw)),
    )
    monkeypatch.setattr(feishu, "load_task_params", lambda *a, **kw: ("recTest", order.task))

    def publish(task, **kwargs):
        return pipeline.publish_from_task_params(task, client=object(), **kwargs)

    [report] = queue.run_queue_loop(
        shop="测试店", max_tasks=1, client=hub, loader=order.loader, publish_fn=publish,
    )
    assert not report["ok"] and "蓝-M" in report["validation_error"]
    assert acknowledgements == [(1, {"ok": False, "error": report["validation_error"]})]
    assert order.writes[0][1]["remark"] == report["validation_error"]


def test_missing_feishu_table_does_not_fall_back_to_cached_attributes(order):
    del order.task["规格模板_list"]
    del order.task["属性模版表"]
    _failure(order, "属性模版表")
    assert order.events == ["下载"]


def test_no_spec_folder_or_attachment_cannot_hide_missing_images(order):
    del order.task["素材附件"]
    order.task["主图"] = ["https://example.invalid/main.jpg"]
    _failure(order, "红-L")
    assert not order.events


def test_direct_image_list_requires_actual_matching_files(order):
    """同名但已被删掉的路径不能计数，URL 里的查询参数也不能参与规格名称匹配。"""
    del order.task["素材附件"]
    order.task["主图"] = ["https://example.invalid/main.jpg"]
    order.task["规格图"] = [
        "https://example.invalid/%E7%BA%A2-L.jpg?size=1",
        str(order.folder / "蓝-M.jpg"),
        "https://example.invalid/蓝-L.jpg",
    ]
    _failure(order, "蓝-M")
    assert "红-L" not in order.writes[0][1]["remark"]
    assert not order.events


def test_template_access_error_does_not_leak_request_url(order):
    del order.task["规格模板_list"]

    def fail(_):
        raise ValueError("https://example.invalid/private")

    order.loader.load_attr_template = fail
    _failure(order, "飞书属性模版表读取失败")
    assert "private" not in order.writes[0][1]["remark"]
    assert order.events == ["下载"]
