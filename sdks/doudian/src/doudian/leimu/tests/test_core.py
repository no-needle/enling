"""抖店类目模板模块的核心单测；不启动浏览器也不访问抖店网络。"""

# pytest：临时目录、异常断言与 monkeypatch 测试夹具。
import pytest

# json：构造/读取测试夹具和报告。
import json

# openpyxl：重新打开生成的模板，核对工作表与可编辑内容。
from openpyxl import load_workbook

from doudian.leimu.category import CategoryError, crawl_all_categories, resolve_category, split_category_path
from doudian.leimu.cli import _add_input_file
from doudian.leimu.service import TemplateCrawler
from doudian.leimu import category as category_module
from doudian.leimu import service as service_module
from doudian.leimu.schema import (
    SchemaError,
    parse_property_definitions,
    validate_schema_body,
)


def _schema(category_id: str = "12345") -> dict:
    """构造覆盖必填、多选、自定义、嵌套选项和最大长度的平台响应。"""
    return {
        "code": 0,
        "data": {
            "context": {"category_id": category_id},
            "model": {
                "goods_category": {"value": {"category_leaf_id": category_id}},
                "category_properties": {
                    "value": {"1": [{"value_id": "10", "value_name": "棉"}]},
                    "items": [
                        {
                            "id": "1",
                            "label": "材质",
                            "required": True,
                            "available": True,
                            "disabled": False,
                            "hidden": False,
                            "placeholder": "请输入",
                            "required_tips": "该项为必填",
                            "rules": [{"type": "max_input_num", "value": 3}],
                            "value": [{"value_id": "10", "value_name": "棉"}],
                            "options": [
                                {"value_id": "10", "value_name": "棉"},
                                {
                                    "value_id": "20",
                                    "value_name": "涤纶",
                                    "children": [{"value_id": "201", "value_name": "再生涤纶"}],
                                },
                            ],
                            "additions": {
                                "ui_type": "multi_select",
                                "diy_type": 1,
                                "max_num": 3,
                                "max_length": 12,
                                "prop_group": {"code": "material", "name": "材质成分"},
                            },
                        },
                        {
                            "id": "2",
                            "label": "品牌",
                            "required": True,
                            "options": [{"value_id": "30", "value_name": "示例品牌"}],
                            "additions": {"ui_type": "select", "diy_type": 0},
                        },
                        {
                            "id": "3",
                            "label": "型号",
                            "additions": {"ui_type": "text", "max_length": 30},
                        },
                        {
                            "id": "4",
                            "label": "里料成分",
                            "required": False,
                            "available": True,
                            "placeholder": "请输入",
                            "rules": [{"type": "max_input_num", "value": 2}],
                            "additions": {
                                "ui_type": "multi_value_measure",
                                "diy_type": 1,
                                "prop_group": {"name": "材质成分"},
                                "measure_templates": [
                                    {
                                        "template_id": 873,
                                        "display_name": "里料成分",
                                        "value_modules": [
                                            {
                                                "module_id": 1854,
                                                "input_type": "enum_diy",
                                                "value_options": [
                                                    {"label": "棉", "value": "棉"},
                                                    {"label": "涤纶", "value": "涤纶"},
                                                ],
                                            }
                                        ],
                                    }
                                ],
                            },
                        },
                    ],
                },
            },
        },
    }


def _category(spec: str = "服装 > 女装 > 连衣裙", leaf_id: str = "12345") -> dict:
    names = [part.strip() for part in spec.split(">")]
    return {
        "category_id": leaf_id,
        "category_leaf_id": leaf_id,
        "input_text": spec,
        "full_path": " > ".join(names),
        "path": [
            {"id": str(100 + index), "name": name, "level": index + 1}
            for index, name in enumerate(names)
        ],
        "source": "walk",
    }


def test_split_category_path_supports_separators_and_levels_list():
    assert split_category_path("服装 > 女装 > 连衣裙") == ["服装", "女装", "连衣裙"]
    assert split_category_path("女装／连衣裙") == ["女装", "连衣裙"]
    # 类目名带斜杠时，levels 列表保留原始名称，不按斜杠再次切开。
    assert split_category_path(["母婴", "儿童肚兜/肚围/护脐带"]) == [
        "母婴",
        "儿童肚兜/肚围/护脐带",
    ]
    with pytest.raises(CategoryError):
        split_category_path("一 > 二 > 三 > 四 > 五")


def test_resolve_partial_searches_exact_leaf_and_rejects_ambiguity(monkeypatch):
    hit = {
        "is_leaf": 1,
        "id": "40",
        "first_cid": "1",
        "first_name": "服装",
        "second_cid": "2",
        "second_name": "女装",
        "third_cid": "40",
        "third_name": "连衣裙",
        "fourth_cid": "0",
        "fourth_name": "",
    }
    monkeypatch.setattr(category_module, "search_category", lambda client, keyword: [hit])
    got = resolve_category(object(), ["女装", "连衣裙"])
    assert got["category_leaf_id"] == "40"
    assert got["full_path"] == "服装 > 女装 > 连衣裙"

    other = dict(hit, third_cid="41", third_name="连衣裙", id="41")
    monkeypatch.setattr(category_module, "search_category", lambda client, keyword: [hit, other])
    with pytest.raises(CategoryError, match="多个叶子"):
        resolve_category(object(), "连衣裙")


def test_resolve_full_path_reuses_existing_parser(monkeypatch):
    captured = {}

    def fake_resolve(client, *levels):
        captured["levels"] = levels
        return {
            "category_id": 88,
            "category_leaf_id": 88,
            "path": [
                {"id": 8, "name": "服装", "level": 1},
                {"id": 18, "name": "女装", "level": 2},
                {"id": 88, "name": "连衣裙", "level": 3},
            ],
            "source": "walk",
        }

    monkeypatch.setattr(category_module, "resolve_category_by_names", fake_resolve)
    got = resolve_category(object(), "服装 > 女装 > 连衣裙")
    assert captured["levels"] == ("服装", "女装", "连衣裙")
    assert got["category_leaf_id"] == 88
    assert got["full_path"] == "服装 > 女装 > 连衣裙"
    assert got["input_text"] == "服装 > 女装 > 连衣裙"


def test_crawl_all_categories_continues_after_failed_branch(monkeypatch):
    mapping = {
        0: [
            {"id": "1", "name": "服装", "enable": 1, "is_leaf": 0, "level": 1},
            {"id": "2", "name": "停用类目", "enable": 0, "is_leaf": 1, "level": 1},
        ],
        "1": [
            {"id": "11", "name": "女装", "enable": 1, "is_leaf": 0, "level": 2},
            {"id": "12", "name": "坏分支", "enable": 1, "is_leaf": 0, "level": 2},
        ],
        "11": [
            {"id": "111", "name": "连衣裙", "enable": 1, "is_leaf": 1, "level": 3}
        ],
    }

    def fake_children(client, cid):
        if str(cid) == "12":
            raise RuntimeError("分支接口失败")
        return list(mapping.get(cid, mapping.get(str(cid), [])))

    monkeypatch.setattr(category_module, "list_category_children", fake_children)
    leaves, errors = crawl_all_categories(object())
    assert [leaf["category_leaf_id"] for leaf in leaves] == ["111"]
    assert leaves[0]["full_path"] == "服装 > 女装 > 连衣裙"
    assert len(errors) == 1
    assert errors[0]["path"] == "服装 > 坏分支"


def test_validate_schema_requires_matching_structure_and_category():
    assert validate_schema_body(_schema("12345"), 12345)["context"]["category_id"] == "12345"
    with pytest.raises(SchemaError, match="不一致"):
        validate_schema_body(_schema("999"), 12345)
    broken = _schema()
    del broken["data"]["model"]["category_properties"]
    with pytest.raises(SchemaError, match="items"):
        validate_schema_body(broken, 12345)


def test_parse_property_definitions_expands_nested_options_and_limits():
    rows, options = parse_property_definitions(_schema())
    assert [row["属性名称"] for row in rows] == ["材质", "品牌", "型号", "里料成分"]
    material = rows[0]
    assert material["是否必填"] == "是"
    assert material["属性分组"] == "材质成分"
    assert material["平台类型"] == "multi_select"
    assert material["是否多选"] == "是"
    assert material["可自定义"] == "是"
    assert material["最大数量"] == 3
    assert material["最大长度"] == 12
    assert material["平台预填值"] == "棉（ID:10）"
    assert material["可选值（名称）"] == "棉；涤纶"
    assert material["平台提示"] == "请输入；该项为必填"
    assert material["平台状态"] == "可用"
    assert json.loads(material["规则（平台原字段）"])[0]["type"] == "max_input_num"
    assert material["填写值"] == ""
    assert json.loads(material["完整定义（JSON）"])["id"] == "1"
    assert rows[1]["可自定义"] == "否"
    measure = rows[3]
    assert measure["平台类型"] == "multi_value_measure"
    assert measure["最大数量"] == 2
    assert measure["可选值（名称）"] == "棉；涤纶"
    assert len(options) == 6
    child = next(item for item in options if item["选项ID"] == "201")
    assert child["父级选项路径"] == "涤纶"
    measure_option = next(item for item in options if item["属性ID"] == "4" and item["选项名称"] == "棉")
    assert "度量模板873" in measure_option["选项来源"]
    assert "模块1854" in measure_option["选项来源"]
    assert measure_option["原始选项（JSON）"] == '{"label":"棉","value":"棉"}'


def test_crawler_generates_workbook_and_resumes_cache_after_failure(tmp_path, monkeypatch):
    specs = ["服装 > 女装 > 连衣裙", "服装 > 女装 > 半身裙"]
    by_spec = {spec: _category(spec, "12345" if "卖" in spec or "连衣" in spec else "67890") for spec in specs}

    def fake_resolve(client, spec):
        return by_spec[spec]

    calls = {"count": 0, "failed_once": set()}

    def flaky_fetch(leaf_id, *, title, pic_urls):
        calls["count"] += 1
        if str(leaf_id) == "67890" and str(leaf_id) not in calls["failed_once"]:
            calls["failed_once"].add(str(leaf_id))
            raise RuntimeError("示例网络错误")
        return _schema(str(leaf_id))

    monkeypatch.setattr(service_module, "resolve_category", fake_resolve)
    crawler = TemplateCrawler(
        object(),
        flaky_fetch,
        output_dir=tmp_path,
        title="测试标题",
        pic_urls=["https://example.test/a.jpg"],
        request_interval=2.0,
        sleep_fn=lambda seconds: None,
    )
    first = crawler.run_specs(specs)
    assert [row["状态"] for row in first] == ["成功", "失败"]
    assert calls["count"] == 2

    template_path = tmp_path / "templates" / "服装_女装_连衣裙__12345.xlsx"
    assert template_path.is_file()
    workbook = load_workbook(template_path, data_only=False)
    assert workbook.sheetnames == ["填写模板", "选项明细", "类目信息"]
    template = workbook["填写模板"]
    header = [cell.value for cell in template[1]]
    header_index = {name: index + 1 for index, name in enumerate(header)}
    assert "属性分组" in header_index
    assert "平台提示" in header_index
    assert "平台状态" in header_index
    assert "规则（平台原字段）" in header_index
    assert "填写值" in header_index
    assert header[-1] == "限制信息（平台原字段）"
    assert template.cell(row=2, column=header_index["属性名称"]).value == "材质"
    assert template.cell(row=2, column=header_index["是否必填"]).value == "是"
    assert template.cell(row=2, column=header_index["平台状态"]).value == "可用"
    assert template.freeze_panes == "A2"
    assert workbook["选项明细"].max_row == 7
    info = dict(
        (row[0].value, row[1].value)
        for row in workbook["类目信息"].iter_rows(min_row=2)
    )
    assert info["叶子类目ID"] == 12345 or str(info["叶子类目ID"]) == "12345"
    assert info["请求标题"] == "测试标题"
    assert "不提交商品" in info["生成说明"]

    first_summary = full_summary = load_workbook(tmp_path / "属性模板汇总.xlsx", data_only=False)
    assert full_summary.sheetnames == ["类目汇总", "属性汇总", "失败记录", "使用说明"]
    assert full_summary["失败记录"].max_row == 2
    assert full_summary["属性汇总"].max_row == 5  # 表头 + 成功类目的 4 个属性
    assert full_summary["类目汇总"].max_row == 3
    first_summary.close()

    # 第二次运行：成功类目直接复用缓存，失败类目重试；无需再次抓取成功类目。
    template_mtime_before = template_path.stat().st_mtime_ns
    calls["count"] = 0
    crawler2 = TemplateCrawler(
        object(),
        flaky_fetch,
        output_dir=tmp_path,
        title="测试标题",
        pic_urls=["https://example.test/a.jpg"],
        request_interval=2.0,
        sleep_fn=lambda seconds: None,
    )
    second = crawler2.run_specs(specs)
    assert [row["状态"] for row in second] == ["复用缓存", "成功"]
    assert calls["count"] == 1
    # 缓存复用只读取已有模板，不尝试覆盖，支持模板文件被外部程序占用的场景。
    assert template_path.stat().st_mtime_ns == template_mtime_before



def test_json_categories_file_supports_levels_and_path(tmp_path):
    source = tmp_path / "categories.json"
    source.write_text(
        json.dumps(
            {
                "categories": [
                    {"levels": ["母婴", "儿童肚兜/肚围/护脐带"]},
                    {"category": "服装 > 女装 > 连衣裙"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    specs = []
    _add_input_file(specs, source)
    assert specs == [["母婴", "儿童肚兜/肚围/护脐带"], "服装 > 女装 > 连衣裙"]


def test_leimu_subcommand(monkeypatch, tmp_path, capsys):
    """子命令前后的会话参数都应生效，错误参数在打开浏览器前被拒绝。"""
    from doudian import cli
    from doudian.leimu import cli as leimu

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    parser = cli.build_parser()
    assert parser.parse_args(["--session", "before.json", "leimu"]).session == "before.json"
    assert parser.parse_args(["leimu", "--session", "after.json"]).session == "after.json"
    assert cli.main(["leimu", "--catalog-only", "-c", "女装"]) == 2
    assert "--catalog-only" in capsys.readouterr().err
    monkeypatch.setenv("DOUYIN_LEIMU_OUTPUT_DIR", "")
    assert leimu._default_output_dir().parts[-3:] == ("doudian", "leimu", "output")
    folder = tmp_path / "doudian" / "leimu"
    folder.mkdir(parents=True)
    (folder / ".env").write_text("DOUYIN_LEIMU_OUTPUT_DIR=custom-output", encoding="utf8")
    # 旧目录中的配置不能修改独立命令的环境，显式注入仍然有效。
    assert cli.main(["leimu"]) == 2
    assert leimu._default_output_dir().name == "output"
    monkeypatch.setenv("DOUYIN_LEIMU_OUTPUT_DIR", "custom-output")
    assert leimu._default_output_dir().name == "custom-output"
