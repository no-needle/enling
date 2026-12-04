# -*- coding: utf-8 -*-
"""商品发布链路（``pdd.publish``）。

模块分工
--------

- ``commit``：``create_new``（申请商品 ID）→ ``edit``（保存草稿）→
  ``v2 commit/submit``（正式发布），三步均已在真机跑通。
- ``_template``：157 字段请求体骨架 + 浅替换（该接口是整包回传语义）。
- ``pipeline``：编排层——图片上传 → 建壳 → 保存 → 提交 → 校验 → 出报告，
  入参直接吃飞书/影刀那套中文键。
- ``feishu``：把飞书多维表的一行变成 ``task_params``，并把结果回写。

典型用法::

    from pdd import PddClient
    from pdd.publish.pipeline import PublishOptions, publish_from_task_params

    client = PddClient()
    client.load_session()
    report = publish_from_task_params(
        {"商品标题": "…", "主图": ["…"], "售价": 2990, "库存": 100},
        client=client,
        options=PublishOptions(do_submit=False),
    )

后续规划（见 ``pdd/docs/README.md`` 待办）：

- ``category``：类目属性模板（``goods_properties`` 的 template_pid 来源）
"""

from .commit import (
    COMMIT_PATH,
    CREATE_PATH,
    SUBMIT_PATH,
    CommitError,
    CreatedGoods,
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
from .pipeline import (
    PublishError,
    PublishOptions,
    build_draft_from_task_params,
    dump_report,
    publish_from_task_params,
    resolve_image_urls,
)

__all__ = [
    "COMMIT_PATH",
    "CREATE_PATH",
    "SUBMIT_PATH",
    "CommitError",
    "CreatedGoods",
    "GalleryImage",
    "GoodsCommit",
    "GoodsDraft",
    "Sku",
    "SpecItem",
    "build_body",
    "cents_to_yuan",
    "create_goods",
    "yuan_to_cents",
    "PublishError",
    "PublishOptions",
    "build_draft_from_task_params",
    "dump_report",
    "publish_from_task_params",
    "resolve_image_urls",
]
