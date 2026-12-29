"""抖店上架的清单入口。由 SDK 选定版本并加载配置后，复用同一份业务回调。"""

# 旧脚本不能仅导入模块就以成功码结束，否则调用方可能把未执行误判成上架成功。
if __name__ == "__main__":
    raise SystemExit("请使用 python -m taskhub_sdk run 任务文件.json")

from .src.publish import JOB_NAME, run

__all__ = ["JOB_NAME", "run"]
