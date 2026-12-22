"""抖店审核下游。每次只查原商品一次，网关负责延迟重排，直接请求平台接口，全程不启动浏览器。"""

# typing 用于标注网关传入的 JSON 字典，商品 ID 始终使用字符串以保留长整数精度。
from typing import Any

from common.runlog import get_logger
from doudian.publish import auto
from .registry import register

JOB_NAME = "doudian_publish_check"


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """只执行店铺核对、审核查询和结果回写，重试也没有创建商品的入口。"""
    receipt = payload.get("pending_review") or {}
    pid = str(receipt.get("product_id") or "").strip()
    product = receipt.get("product")
    if not pid.isdigit() or int(pid) <= 0 or not isinstance(product, dict) or not product:
        raise auto.AutoPublishError("审核任务缺少上架回执中的商品 ID 或商品资料")
    shop_info = payload.get("shop_info") or {}
    shop = str(receipt.get("shop") or "").strip()
    record_id = str(receipt.get("record_id") or "").strip()
    if not shop or (shop_info.get("name") and shop_info["name"] != shop):
        raise auto.AutoPublishError("审核任务店铺与上架回执不一致")
    if any(rid and rid != record_id for rid in (payload.get("record_id"), auto._record_id_of(product))):
        raise auto.AutoPublishError("审核任务飞书记录与上架回执不一致")

    log = get_logger(JOB_NAME)
    progress = payload.get("review_retry") or receipt.get("progress") or {}
    report = {"ok": [], "warn": [], "block": [], "记录id": record_id}
    auto.attach_product_identity(report, pid)
    update_feishu = bool(payload.get("update_feishu", True))
    loader = None
    if record_id and update_feishu:
        loader = auto.DoudianFeishuLoader()
        path = auto._pending_receipt_path(loader, record_id, shop)
        # 同一记录再次送审后，过期查询不能覆盖新商品的状态或删除它的回执。
        if receipt.get("requires_receipt") or path.is_file():
            if not auto._receipt_matches(path, pid):
                raise auto.AutoPublishError("原商品回执已清理或更换，请核对最新上架任务")
            report["_pending_receipt"] = path

    # 上架时已在原 Worker 保存店铺会话，复查仅使用该会话，不打开页面或自动切换店铺。
    retry = auto._review_once(None, report, None, progress, review_shop=shop)

    if retry:
        # 兼容老回执和首次回写失败的任务。状态是否写入与是否命中过平台列表分开记录。
        retry["pending_written"] = bool(progress.get("pending_written"))
        if update_feishu and record_id and not retry["pending_written"]:
            auto._writeback_feishu(report, loader=loader, record_id=record_id, do_submit=True,
                                   update_feishu=update_feishu, log=log)
            if report.get("block"):
                return {"job": JOB_NAME, "ok": False, "report": report}
            retry["pending_written"] = not report.pop("_writeback_failed", False)
        report.pop("_pending_receipt", None)
        log.info("步骤:商品 %s 等待下次审核核验，第 %s 次", pid, retry["attempt"])
        return {"job": JOB_NAME, "ok": True, "review_retry": retry, "report": report}

    # 仅发布记录确认通过的商品进入成功回写，审核驳回只回填状态和平台原因。
    if report.get("商品核验") == "审核驳回":
        report["published_specs"] = []
        auto._writeback_feishu(report, loader=loader, record_id=record_id, do_submit=True,
                               update_feishu=update_feishu, log=log)
    else:
        auto._finish_publish(report, product, loader, record_id, True, update_feishu,
                             bool(payload.get("write_db", True)), log)
    # 回写失败保留回执，重跑本查询只会复查原商品。
    if report.pop("_writeback_failed", False):
        report["block"].append("审核结果已确认，飞书回写失败，请重试审核查询")
    return {"job": JOB_NAME, "ok": not report["block"], "report": report}


register(JOB_NAME, run)
