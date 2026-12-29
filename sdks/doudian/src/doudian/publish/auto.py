"""旧抖店上架入口。仅在旧调用方请求具体操作时才加载独立应用的处理流程。"""
from domains.doudian_publishing import auto as _receipts


def __getattr__(name):
    if name in {"publish_from_task_params", "publish_one_record"}:
        from applications.doudian_publish.src import workflow
        return getattr(workflow, name)
    if name in {"_stock_delivery_days", "_spec_binding_error"}:
        from applications.doudian_publish.src import policies
        return getattr(policies, name)
    # 新版将跨应用共享的回执操作提升为公开方法，旧调用方仍可使用原有下划线名称。
    if name.startswith("_") and not name.startswith("__") and not hasattr(_receipts, name):
        name = "env_value" if name == "_env" else name[1:]
    return getattr(_receipts, name)
