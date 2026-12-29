"""识别签名交付协议，未安装签名模块时仍允许普通应用运行。"""

def _signed(job):
    """历史协议保留独立命名空间，普通源码与 ZIP 均不得占用。"""
    return job.startswith("plugin_")


def _plugins():
    # 独立 SDK 和最小 Worker 可以没有恩零插件模块，完整客户端按调用时的激活版本解析签名包。
    try:
        import enling_plugins
    except ModuleNotFoundError as exc:
        if exc.name != "enling_plugins":
            raise
        return None
    return enling_plugins
