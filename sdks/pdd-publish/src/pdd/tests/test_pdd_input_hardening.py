# -*- coding: utf-8 -*-
"""输入侧加固（2026-12-07 修）：附件名、多选属性、外链图片临时目录。

1. **附件名可写到素材目录之外**
   素材下载器直接 ``work / name`` 当压缩包路径，附件名带 ``../`` 或绝对路径
   就能把文件写到目录之外，解压成功后还会 ``unlink()`` 那个路径。抖店侧不校验，
   pdd 入口这层先挡住（超过范围的文件只读不改）。

2. **多选属性被静默截断成第一个值**
   ``attr._as_text`` 对列表只取 ``value[0]``，于是「室内 / 户外」只剩「室内」。
   对照 attr.py 中 2026-12-14 的抓包，合法多选应按同一属性拆成多条，
   任一值找不到选项时仍须明确报错。属性名校验不能改变这个约定。

3. **外链图片临时目录从不清理**
   ``resolve_image_urls`` 用 ``mkdtemp`` 建目录后不管成功失败都不删，常驻 worker
   会把系统 temp 攒满。现在整次调用包在 ``TemporaryDirectory`` 里。
"""

# 延迟求值类型标注，保持与业务模块的类型声明一致。
from __future__ import annotations

# pytest 通过参数化覆盖危险附件名，用 raises 检查属性错误是否上报。
import pytest

from pdd.attr import AttrError, build_properties
from applications.pdd_publish.src import pipeline
from applications.pdd_publish.src.feishu import PddFeishuError, _assert_safe_attachment_names


# ── 附件名 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "bad_name",
    [
        "../../evil.zip",
        "..\\..\\evil.zip",
        "/etc/evil.zip",
        "C:\\Windows\\evil.zip",
        "sub/evil.zip",
        "..",
        "~/.ssh/evil.zip",
    ],
)
def test_path_like_attachment_names_are_rejected(bad_name):
    product = {"素材附件": [{"name": bad_name, "id": "tok"}]}

    with pytest.raises(PddFeishuError) as excinfo:
        _assert_safe_attachment_names(product)

    assert "不能带路径成分" in str(excinfo.value)


def test_normal_attachment_name_passes():
    product = {
        "素材附件": [{"name": "会阴冲洗器.zip", "id": "t1"}],
        "其他图片": [{"name": "压缩包_会阴冲洗器.zip", "id": "t2"}],
        "选择素材": [{"text": "会阴冲洗器-20261130025", "type": "text"}],
    }

    _assert_safe_attachment_names(product)  # 不抛即通过


def test_nested_attachment_name_is_checked():
    """名字藏在嵌套列表里也要扫到。"""
    product = {"其他图片": [{"nested": [{"name": "a/b.zip"}]}]}

    with pytest.raises(PddFeishuError):
        _assert_safe_attachment_names(product)


# ── 多选属性 ───────────────────────────────────────────────────────


def _multi_choice_template() -> dict:
    return {
        "id": 42661,
        "modules": [
            {
                "id": 55533,
                "propertys": [
                    {
                        "id": 654789,
                        "name_alias": "适用场景",
                        "pid": 176,
                        "ref_pid": 1885,
                        "control_type": 2,
                        "values": {
                            "content": [
                                {"vid": 13489, "value": "室内"},
                                {"vid": 13490, "value": "户外"},
                            ]
                        },
                    }
                ],
            }
        ],
    }


@pytest.mark.parametrize("source", ["上架属性", "attributes"])
def test_pdd_metadata_excluded_from_validation_and_payload(source, monkeypatch):
    from pdd import attr

    row = {
        "产品简称__": [{"text": "产褥垫_经典款", "type": "text"}],
        "属性模版名称": "模板A", "属性模板名称": "模板A", "渠道类目": "看护垫",
        "销售渠道": "拼多多", "自动编号": 5, "品牌": "哇爱",
    }
    template = {"modules": [{"id": 1, "propertys": [{"name_alias": "品牌"}]}]}
    task = {source: row, "商品属性模板": template}
    names = pipeline._attribute_names(task)
    assert names == ["品牌"]
    pipeline._check_platform_names(names, template, 15393)
    seen = []
    monkeypatch.setattr(attr, "build_properties", lambda _, attrs: seen.append(attrs) or [])
    monkeypatch.setattr(pipeline, "_attrs_to_properties", lambda attrs, *_: seen.append(attrs) or [])
    monkeypatch.setattr(pipeline, "_load_property_map", lambda: {})
    pipeline._build_properties(task)
    assert seen == [{"品牌": "哇爱"}, {"品牌": "哇爱"}]
    assert "产品简称__" in row
    row["未知业务属性"] = "值"
    with pytest.raises(pipeline.PublishError, match="找不到：未知业务属性$"):
        pipeline._check_platform_names(pipeline._attribute_names(task), template, 15393)


def test_multi_value_attribute_preserves_each_option():
    """只有已知属性名和有效选项才能通过，且每个选择应保留自己的 vid。"""
    template = _multi_choice_template()
    attrs = {"适用场景": ["室内", "户外"]}
    pipeline._check_platform_names(list(attrs), template, 123)
    props = build_properties(template, attrs)
    assert [(p["template_pid"], p["vid"], p["content"]) for p in props] == [
        (654789, 13489, "室内"), (654789, 13490, "户外"),
    ]


def test_multi_value_attribute_rejects_unknown_option():
    with pytest.raises(AttrError) as excinfo:
        build_properties(_multi_choice_template(), {"适用场景": ["室内", "无效选项"]})

    message = str(excinfo.value)
    assert "适用场景" in message
    assert "无效选项" in message
    assert "室内、户外" in message


def test_single_value_attribute_still_works():
    props = build_properties(_multi_choice_template(), {"适用场景": ["室内"]})

    assert len(props) == 1
    assert props[0]["vid"] == 13489
    assert props[0]["content"] == "室内"


def test_pipeline_turns_attr_error_into_publish_error():
    """attr 层的 AttrError 必须翻成编排层 PublishError，不能被兜底路径吞掉。"""
    task = {
        "商品属性模板": _multi_choice_template(),
        "上架属性": {"适用场景": ["室内", "无效选项"]},
    }

    with pytest.raises(pipeline.PublishError) as excinfo:
        pipeline._build_properties(task)

    assert "适用场景" in str(excinfo.value)


# ── 外链图片临时目录 ───────────────────────────────────────────────


def _spy_temporary_directory(monkeypatch) -> dict:
    """把 pipeline 用的 TemporaryDirectory 换成会记录 cleanup 的子类。"""
    import tempfile as real_tempfile

    seen: dict = {}

    class Spy(real_tempfile.TemporaryDirectory):  # type: ignore[misc]
        def cleanup(self) -> None:
            seen["cleaned"] = True
            super().cleanup()

    monkeypatch.setattr(pipeline.tempfile, "TemporaryDirectory", Spy)
    return seen


def test_temp_dir_cleaned_after_upload(monkeypatch):
    """已托管 URL 不需要下载，但目录照样要建了再清掉（生命周期由外壳管）。"""
    seen = _spy_temporary_directory(monkeypatch)

    urls = pipeline.resolve_image_urls(
        ["https://pfs.pinduoduo.com/demo.jpg"],
        galerie=object(),  # 全托管，不会真的上传
        options=pipeline.PublishOptions(),
    )

    assert urls == ["https://pfs.pinduoduo.com/demo.jpg"]
    assert seen.get("cleaned") is True


def test_temp_dir_cleaned_when_download_fails(monkeypatch):
    """下载炸了也要清理：不能把半截文件留在系统 temp 里。"""
    seen = _spy_temporary_directory(monkeypatch)

    def boom(*_args, **_kwargs):
        raise RuntimeError("下载炸了")

    monkeypatch.setattr(pipeline, "_download", boom)

    with pytest.raises(RuntimeError):
        pipeline.resolve_image_urls(
            ["https://example.com/a.jpg"],
            galerie=object(),
            options=pipeline.PublishOptions(),
        )

    assert seen.get("cleaned") is True
