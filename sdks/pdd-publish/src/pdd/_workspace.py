"""工作区兼容导出。旧调用方可以按需转到独立应用实现。"""



# 只在旧入口加载时兼容顶层导出，独立安装的 SDK 无需携带任何应用代码。
from . import publish as _publish


def _legacy_publish(name):
    if name in {"PublishOptions", "PublishError", "dump_report", "publish_from_task_params",
                "build_draft_from_task_params", "resolve_image_urls"}:
        from .publish import pipeline
        return getattr(pipeline, name)
    raise AttributeError(name)


_publish.__getattr__ = _legacy_publish
__getattr__ = _legacy_publish
