# -*- coding: utf-8 -*-
"""天猫纯接口上架任务：飞书参数 → 类目/schema/传图/组表 → 草稿或正式上架。

对齐影刀 JYD-SJ101 主链业务步骤，**不点 UI 表单**。

入参
----
- ``task_param`` / ``task_params``：飞书 prepare 原样字段（或已映射字典）
- ``prepared_upstream_task_id``：网关准备下游标记；有则强制吃 ``task_param``
  （对齐 ``doudian_publish`` / ``pdd_publish``）
- ``record_id``：缺商品参数时走 ``feishu_prepare_product`` 拉单
- ``submit_mode``：``formal``（默认，立即上架）| ``warehouse_draft``（仅存草稿）
- ``update_feishu``：有 record_id 时默认回写上架状态/商品ID
- ``ensure_login`` / ``export_session``：默认开；浏览器只为拿 Cookie
- ``cat_id``：可跳过类目递归；也可写在飞书字段 ``天猫类目ID`` 等
- ``write_db``：正式上架成功后写 MySQL（默认 True；对齐抖店 / 影刀 process33）
- ``slider_retry``：提交遇滑块/x5sec 阻塞解阻后的重试次数（默认 3）
- ``anti_risk`` / ``pace``：传图张间、传图后、上架后随机等待（见 ``tmall.anti_risk``）
- ``use_probe_defaults``：仅本色刀纸联调；生产正式上架勿开
"""

from .src.base import JOB_NAME
from .src.workflow import run

__all__ = ["JOB_NAME", "run"]
