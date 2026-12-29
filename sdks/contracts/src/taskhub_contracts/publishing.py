"""读取本地可信的上架流程声明，启动时验证渠道、提交模式和回执处理器。"""

import json  # 只解析随部署发布的配置，任务输入不能覆盖路由。
from pathlib import Path  # 相对协议包定位，Server 和 Worker 不需要应用源码。

from . import PREPARE_PRODUCT_JOB

QUERY_JOB = "feishu_query_records"
PRODUCT_STEPS = (QUERY_JOB, PREPARE_PRODUCT_JOB)
# 注册信息只在首次创建时生效。编辑清单不能覆盖管理员修改过的并发、开关或参数。
PRODUCT_NODES = json.loads((Path(__file__).parent / "workflows/product_nodes.json").read_text("utf8"))
if not set(PRODUCT_STEPS) <= PRODUCT_NODES.keys():
    raise ValueError("缺少商品查询或准备节点")
for _name, _node in PRODUCT_NODES.items():
    if (not _name.isidentifier() or not isinstance(_node, dict) or not _node.get("display_name")
            or set(_node) - {"display_name", "description", "env_packages", "max_concurrency", "default_payload"}):
        raise ValueError(f"商品节点注册配置无效 {_name}")


def _validate_flows(flows):
    """当前协议支持任务内处理、核验回执、同设备异步审核，拒绝未知处理器及循环。"""
    channels, reviews = set(), set()
    for job, rule in flows.items():
        channel, receipt = rule["channel"], rule["receipt"]
        if (rule.get("downgrade") not in (None, "stored", "live")
                or job in PRODUCT_NODES or not job.isidentifier() or not channel or channel in channels or not rule["platform"].isidentifier()
                or receipt not in {"standard", "verification", "pending_review"}):
            raise ValueError(f"非法平台或渠道重复 {job}")
        channels.add(channel)
        formal, trial = rule["formal"], rule["trial"]
        # 同一应用的试跑和正式参数必须完整配对，防止漏传后使用正式提交默认值。
        if not ((formal.get("do_submit") is True and trial.get("do_submit") is False)
                or (formal.get("submit_mode") == "formal" and trial.get("submit_mode") == "warehouse_draft")):
            raise ValueError(f"提交模式不完整 {job}")
        # 现有三种回执各自对应一种提交协议。混用时应用可能忽略未知字段并正式提交。
        options = {"verification": {"do_submit", "dry_run"}, "pending_review": {"do_submit"},
                   "standard": {"submit_mode"}}
        if set(formal) != set(trial) or set(formal) != options[receipt]:
            raise ValueError(f"不允许的提交选项 {job}")
        if receipt == "verification" and (trial.get("dry_run") is not True or formal.get("dry_run") is not False):
            raise ValueError(f"核验应用必须声明试跑选项 {job}")
        if receipt == "pending_review":
            target, delay = rule.get("review", ""), rule.get("delay_seconds")
            if (not target.isidentifier() or target in {*flows, *PRODUCT_NODES, *reviews}
                    or type(delay) is not int or delay < 1 or not rule.get("review_name")):
                raise ValueError(f"审核配置无效 {job}")
            reviews.add(target)
        elif "review" in rule:
            raise ValueError(f"任务内处理不能同时声明审核节点 {job}")
    return flows


PUBLISH_FLOWS = _validate_flows(json.loads(
    (Path(__file__).parent / "workflows/publishing.json").read_text("utf8")))
REVIEW_FLOWS = {flow["review"]: flow for flow in PUBLISH_FLOWS.values() if flow.get("review")}
REVIEW_PARENTS = {job for job, flow in PUBLISH_FLOWS.items() if flow.get("review")}
VERIFY_JOBS = {job for job, flow in PUBLISH_FLOWS.items() if flow["receipt"] == "verification"}
