"""工作区兼容导出。旧调用方可以按需转到独立应用实现。"""



# 根目录是旧调用方专用入口。按需解析业务接口，独立平台 wheel 不会导入上架流程。
def __getattr__(name):
    if name in {"AutoPublishError", "publish_one_record"}:
        from .publish import auto
        return getattr(auto, name)
    if name in {"build_product_link", "publish_product"}:
        from .publish import pipeline
        return getattr(pipeline, name)
    raise AttributeError(name)
