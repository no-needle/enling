"""飞书准备节点将商品读取结果转换为调度回执。归档商品不能再次派发，临时错误交给网关重试。"""

from taskhub_feishu.auth import FeishuApiError
from taskhub_contracts import PREPARE_PRODUCT_JOB as JOB_NAME
from domains.product.load import build_bitable_client
from domains.product.prepare import MissingProduct, describe_prepare_error, load_product


def run(payload):
    """保持原任务回执结构，允许调用方替换飞书客户端用于离线测试。"""
    # 独立调试也加载业务配置，保留 Worker 注入的环境值。
    source = payload.get("source", payload)
    if not isinstance(source, dict) or not str(source.get("record_id") or "").strip():
        return {"ok": False, "error": "缺少飞书 record_id"}
    try:
        product = load_product(source, client_factory=build_bitable_client)
    except MissingProduct as exc:
        if exc.args[0]:
            return {"ok": True, "report": {"skipped": True, "skip_reason": "飞书历史表确认商品已上架，跳过重复发布"}}
        return {"ok": False, "retryable": False, "error": "飞书主表记录不存在（1254043），历史表未能确认已上架，请核对链接编号和记录 ID"}
    except Exception as exc:
        retryable, error = describe_prepare_error(exc)
        return {"ok": False, "retryable": retryable, "error": error}
    return {"ok": True, "task_param": product}
