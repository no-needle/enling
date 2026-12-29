"""将回执转换为管理端可见的业务摘要。输出只取允许字段，绝不整体转发任务参数。"""

from . import PREPARE_PRODUCT_JOB
from .collection_jobs import COLLECTION_JOBS
from .publishing import QUERY_JOB, REVIEW_FLOWS, REVIEW_PARENTS


def _output_fields(value):
    """飞书关联属性可能再次包含附件或账号对象，逐层过滤授权字段。"""
    if isinstance(value, list):
        return [_output_fields(item) for item in value]
    if isinstance(value, dict):
        hidden = ("token", "password", "secret", "cookie", "authorization", "密码", "令牌")
        return {key: _output_fields(item) for key, item in value.items()
                if key.lower() not in ("extra", "shop_info", "accounts", "login_id", "phone")
                and not any(word in key.lower() for word in hidden)}
    return value


def _business_output(job, body, result, ok):
    """流程执行成功与商品审核通过是两个独立结论。禁止把完整账号或浏览器报告当成输出。"""
    if job == QUERY_JOB:
        return {"执行结果": "飞书查询完成" if ok else "飞书查询失败", "查询条数": result.get("total"),
                "已生成任务数": len(body.get("downstream_task_ids", {})) if ok else 0}
    if body.get("fanout") and ok:
        return {"执行结果": "已生成子任务", "任务数": len(body.get("downstream_task_ids", {}))}
    if job in COLLECTION_JOBS:
        return {"执行结果": COLLECTION_JOBS[job]["name"] + ("成功" if ok else "失败"),
                **{k: result[k] for k in ("batch_id", "total", "counts", "day", "page", "created", "updated", "dry_run") if k in result}}
    if job == PREPARE_PRODUCT_JOB:
        product = result.get("task_param")
        if not ok:
            return {"执行结果": "飞书查询失败"}
        if not isinstance(product, dict):
            return None
        # 飞书附件的 extra 内嵌授权信息，仅展示文件名和大小。
        fields = {key: product[key] for key in (
            "记录id", "链接编号", "销售产品", "销售渠道", "销售店铺", "完整类目", "渠道类目", "品牌",
            "链接长标题", "产品短标题", "运费模版", "属性模版名称", "规格模版名称", "上架属性",
            "规格参数名", "规格模板_list", "上架状态", "商品ID",
        ) if key in product}
        for key in ("素材附件", "其他图片"):
            if isinstance(product.get(key), list):
                fields[key] = [{k: item.get(k) for k in ("name", "size")}
                               for item in product[key] if isinstance(item, dict)]
        return {"执行结果": "飞书查询成功", "查询结果": _output_fields(fields)}
    if job not in REVIEW_PARENTS and job not in REVIEW_FLOWS:
        return None
    report = result.get("report")
    report = report if isinstance(report, dict) else {}
    receipt = result.get("pending_review") or body.get("pending_review")
    receipt = receipt if isinstance(receipt, dict) else {}
    progress = result.get("review_retry") or receipt.get("progress")
    pid = report.get("商品ID") or receipt.get("product_id")
    state = report.get("商品核验")
    output = {}
    if isinstance(progress, dict) and (result.get("review_retry") or result.get("pending_review")):
        # 已提交但未得到最终结论时统一显示审核中，保留异常和空列表次数供排查。
        state = "审核中"
        output["查询进度"] = {k: progress[k] for k in ("attempt", "errors", "missing", "seen_pending") if k in progress}
    if state in ("详情可见", "审核通过"):
        label = "上架成功"
        if report.get("商品链接"):
            output["商品链接"] = report["商品链接"]
    elif state == "审核驳回":
        label = state
        output["审核原因"] = report.get("审核原因") or "请到抖店后台查看"
    elif state in ("审核中", "待核验"):
        label = "审核中"
    elif state == "核验失败":
        label = state
    else:
        return None
    if pid:
        output["商品ID"] = str(pid)
    if receipt:
        output["查询参数"] = {k: receipt[k] for k in ("product_id", "record_id", "shop") if k in receipt}
        product = receipt.get("product")
        output["查询参数"]["link_no"] = body.get("link_no") or (
            product.get("链接编号") if isinstance(product, dict) else None
        )
    return {"执行结果": label, **output}
