# -*- coding: utf-8 -*-
"""示例：用纯接口新建一个「奶粉储存盒/奶粉盒」类目的**草稿**（不提交审核）。

为什么单独给这份示例
-------------------
pipeline 的入参是「中文键的 task_params」，和 `doudian`/飞书那套字段名不同；
新同学最常踩的三个坑是：

1. **类目要数字 ID**：``cat_id=14883``（= 本地映射里「奶粉储存盒/奶粉盒」的末级 ID），
   只写「奶粉盒」这种文本，pipeline 不认识（文本→ID 的解析在
   ``applications.pdd_publish.src.workflow._resolve_category`` 里做：先在线四级下钻，失败再落本地映射）；
2. **价格单位是分**：``售价=890`` 表示 8.90 元；
3. **主图可以是「已托管 URL」**：``https://pfs.pinduoduo.com/...`` 这类图床地址会直接复用，
   不下载也不上传；给本地路径（或 http 远程图）才会走 galerie 三段式上传。

运行（仓库根目录）：
    python -m pdd.docs.examples.new_draft_milk_powder_box
或：
    python pdd/docs/examples/new_draft_milk_powder_box.py   # 需要 PYTHONPATH=.

返回里 ``submitted=False`` 表示只保存了草稿，``goods_id`` 是拼多多给的商品 ID。
"""

import json

from taskhub_core.envload import load_envs

load_envs("pdd")

from pdd.client import PddClient
from applications.pdd_publish.src.pipeline import PublishOptions, publish_from_task_params

# 一张已经托管在拼多多图床的主图（复用旧商品图，避免每次上传）
IMAGE = (
    "https://pfs.pinduoduo.com/L90kF29921B4oHjAgRgc55akrOYHOdmytPdc0f0H8H4Eaed975Uv8nEKi2lysNMyywzvv8oQLuX9"
    "qObTIB8s19ldrARkPR7_1Kat-N6BLjTgG-Z-rF9mXhe5WYNnC0hIWFiExHvHpvE6yWYk0rMHfa_fU5lRpCTphky46cv9Erra9vM6Fl"
    "PVZ7dej1R9PDbnj33Dgyd0pbFnroQexNL-9H2dCbX4vPdD8w.jpeg"
)

TASK = {
    "商品标题": "哇爱奶粉袋一次性便携 宝宝外出分装 试用装",
    "产品短标题": "哇爱奶粉袋便携装",          # 会按平台规则归一（模板短题要 8~20 字）
    "完整类目": "婴童用品>水杯/餐具/研磨/附件>奶粉储存盒/奶粉盒",
    "cat_id": 14883,                            # 末级类目数字 ID（必需）
    "cat_ids": [14883],                          # 只给末级也够：实测保存草稿 result=true
    "售价": 890,                                 # 单位：分（8.90 元）
    "市场价": 1990,                              # 缺省或低于售价时 pipeline 会自动兜底
    "库存": 1000,
    "重量克": 200,
    "主图": [IMAGE],
}


def main() -> dict:
    # 用多账号仓库里的账号读 Cookie；auto_persist 默认 True，Cookie 变化会实时落盘
    client = PddClient(account="哇爱-旗舰店")
    client.load_session()

    report = publish_from_task_params(
        TASK,
        # do_submit=False：只保存草稿；verify=False：没提交就不用抓线上页
        options=PublishOptions(do_submit=False, verify=False),
        client=client,
    )
    summary = {
        "ok": report.get("ok"),
        "submitted": report.get("submitted"),
        "goods_id": report.get("goods_id"),
        "goods_commit_id": report.get("goods_commit_id"),
        "steps": [step.get("step") for step in report.get("steps") or []],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    main()
