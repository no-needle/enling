"""工作区兼容导出。旧调用方可以按需转到独立应用实现。"""



# 旧导入只在本仓兼容，发布到设备的 SDK 仍只提供平台接口。
from . import publish as _publish


def _legacy_publish(name):
    if name == "map_prepare_to_publish":
        from .publish import feishu_map
        return feishu_map.map_prepare_to_publish
    if name in {"load_spec_code_map", "write_one_published_to_db"}:
        from .publish import spec_db
        return getattr(spec_db, name)
    raise AttributeError(name)


_publish.__getattr__ = _legacy_publish
