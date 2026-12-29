"""兼容平台工具命令，业务任务仍通过 taskhub_sdk 执行。"""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
