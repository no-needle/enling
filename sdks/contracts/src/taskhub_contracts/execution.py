"""适配已有调度信封与业务回执。只处理字典，调度进程不加载任何应用实现。

保留历史应用的运行编号、审核交接和草稿语义。新增普通节点默认按标准 ok/error 返回。
"""

from . import _SPLIT_JOB
from .collection_jobs import BROWSER_COLLECTORS, PLAN_JOBS
from .publishing import PUBLISH_FLOWS, REVIEW_PARENTS, VERIFY_JOBS

# 拼多多采集单元也可能使用设备上的浏览器登录。计划只访问飞书，不占浏览器名额。
BROWSER_JOBS = (*PUBLISH_FLOWS, *BROWSER_COLLECTORS, *(job for job, rule in PLAN_JOBS.items() if rule["browser"]))
REQUIRE_RUN_ID = frozenset(VERIFY_JOBS)


def _execution_payload(job, payload, raw, task_id, run_id):
    """只有领取信封可以授予延迟审核和父任务租约，忽略业务参数中的同名字段。"""
    if job in REVIEW_PARENTS:
        # 只接受网关领取信封中的能力标记，防止普通业务参数让旧网关丢失审核结果。
        payload = dict(payload)
        payload.pop("_defer_doudian_review", None)
        if raw.get("defer_doudian_review") and raw.get("report_result"):
            payload["_defer_doudian_review"] = True
    if job == _SPLIT_JOB:
        # 只信任领单信封，覆盖外部请求可能夹带的父任务身份。
        payload = {**payload, "_split_lease": {"task_id": task_id, "run_id": run_id}}
    return payload


def _ack_fields(job, result, raw, ok, err):
    """将旧应用的报告映射为跳过标志、提示和允许回传给网关的结果。"""
    result_dict = result if isinstance(result, dict) else {}
    report = result_dict.get("report")
    detail = report if isinstance(report, dict) else {}
    reports = result_dict.get("reports")
    # 常驻队列把每条结果放在 reports，单次任务放在 report。
    if (
        not detail
        and isinstance(reports, list)
        and reports
        and all(isinstance(item, dict) and item.get("skipped") for item in reports)
    ):
        detail = {"skipped": True, "skip_reason": "本轮任务均已跳过"}
    published_skip = ok and detail.get("skipped") is True
    dry_run = ok and not published_skip and detail.get("dry_run") is True
    verification = detail.get("verify") or {}
    # 拼多多以核验返回的 ok 为准，后台已受理也可能是正常终态。未知结果不得重发。
    pdd_pending = job in VERIFY_JOBS and ok and (
        detail.get("submission_uncertain")
        or (detail.get("submitted") and verification.get("ok") is not True)
    )
    saved_draft = job in VERIFY_JOBS and ok and detail.get("draft_only") is True
    skipped = published_skip or dry_run or pdd_pending or saved_draft
    if pdd_pending:
        ack_error = "提交结果待核验，请查询原商品，勿重发"
    elif published_skip:
        ack_error = detail.get("skip_reason") or "商品已上架，本次跳过提交"
    elif saved_draft:
        ack_error = "已保存草稿，未正式提交"
    elif dry_run:
        ack_error = "试跑未提交"
    else:
        ack_error = err
    send_result = bool(
        raw.get("report_result") or raw.get("has_downstream") or skipped
    )
    if raw.get("defer_doudian_review") and job in REVIEW_PARENTS and not skipped:
        # 网关只需要审核交接信息，不上传整份素材、表单和运行日志。
        ack_result = {"pending_review": result_dict["pending_review"]} if result_dict.get("pending_review") else {}
        # 直接上架没有下游回执，仍要保留买家可见的链接。只发送业务结果字段。
        if isinstance(report, dict):
            ack_result["report"] = {key: report[key] for key in (
                "商品核验", "商品ID", "商品链接", "审核原因"
            ) if key in report}
    else:
        ack_result = result
    return bool(skipped), ack_error, ack_result if send_result else None
