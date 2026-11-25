"""飞书原始 record → task_params 整形。"""

from __future__ import annotations

from doudian.publish.feishu.load import shape_task_params_from_record


def test_shape_sample_record():
    record = {
        "id": "reczz28cFKACrutn",
        "record_id": "reczz28cFKACrutn",
        "fields": {
            "链接编号": "LBLJ2026112118834",
            "销售渠道": [
                {
                    "record_ids": ["rec2867NI4OvHT"],
                    "table_id": "tbl9cpNHDEMtMhXJ",
                    "text": "抖音",
                    "type": "text",
                }
            ],
            "销售产品": [{"text": "本色刀纸", "type": "text"}],
            "销售店铺": [{"text": "哇爱昶安母婴专卖店", "type": "text"}],
            "运费模版": [{"text": "抖音运费模板【金豪炜0902】", "type": "text"}],
            "属性模版名称": "本色刀纸_抖音_待产用品_2026101809",
            "属性模版表": [
                {
                    "link": "https: //waibabymother.feishu.cn/base/APP?table=TBL",
                    "text": "待产用品_抖音",
                    "type": "url",
                }
            ],
            "规格模版": [
                {
                    "record_ids": ["reczz28OlMvXNzFD"],
                    "table_id": "tblRbns0nPMBAnb9",
                    "text": "本色刀纸_抖音_规格_20261018062",
                    "type": "text",
                }
            ],
            "完整类目": [{"text": "母婴用品>孕产妇用品>待产用品", "type": "text"}],
            "品牌": "哇爱",
            "链接长标题": "长标题",
            "产品短标题": "短标题",
            "上架状态": "待上架",
            "选择素材": [
                {
                    "record_ids": ["reczz28cFGo2TBIe"],
                    "table_id": "tbleNuZSW2NPh5CL",
                    "text": "本色刀纸-20261121012",
                    "type": "text",
                }
            ],
            "主图首图-电脑": [
                {
                    "file_token": "tok",
                    "url": "https: //open.feishu.cn/x",
                }
            ],
        },
    }
    out = shape_task_params_from_record(record)
    assert out["链接编号"] == "LBLJ2026112118834"
    assert out["销售渠道"] == "抖音"
    assert out["销售店铺"] == "哇爱昶安母婴专卖店"
    assert out["规格模版名称"] == "本色刀纸_抖音_规格_20261018062"
    assert out["记录id"] == "reczz28cFKACrutn"
    assert out["属性模版表"][0]["link"].startswith("https://")
    assert out["主图首图-电脑"][0]["url"].startswith("https://")
    assert "上架属性" not in out
    assert "规格模板_list" not in out
