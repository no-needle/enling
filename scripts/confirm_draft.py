"""备用终端审批入口。与网页使用相同的本人预览、确认和回执接口，不能直接创建调度任务。"""

import getpass  # 写权限凭据仅从终端无回显读取，不经过模型或命令行参数。
import json  # 将网关预览渲染为可核对的文本。
from pathlib import Path  # 从仓库根定位网关地址配置。
import re  # 限制编号和控制字符，避免目录穿越或伪造终端提示。
import sys  # 仅允许交互终端执行人工确认。
from urllib.parse import urlsplit  # 仅允许回环 HTTP 或远程 HTTPS。

from dotenv import dotenv_values  # 读取助手配置中的网关地址，不使用只读机器人身份写入。
import requests  # 禁用重定向和自动重试，避免一次确认导致多次提交。


def _confirm(draft_id, origin):
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", draft_id):
        raise ValueError("草稿编号无效")
    base = urlsplit(origin)
    if (not base.hostname or base.username is not None or base.path not in ("", "/")
            or base.query or base.fragment or not (base.scheme == "https" or
            (base.scheme == "http" and base.hostname in ("localhost", "127.0.0.1", "::1")))):
        raise ValueError("请配置正确的 TASKHUB_AI_URL 网关源地址")
    print("审批网关", origin)
    token = getpass.getpass("审批用户的管理端 JWT（不保存）：").strip()
    if not token:
        raise ValueError

    def _review(body):
        # 只允许固定路由，管理端登录凭据不能交给 MCP 或写入临时文件。
        res = requests.post(origin.rstrip("/")+"/api/admin/ai-drafts/"+draft_id,
                            json=body, headers={"Authorization": "Bearer "+token},
                            timeout=15, allow_redirects=False)
        if res.status_code != 200:
            raise SystemExit(f"审批请求未成功（HTTP {res.status_code}），请用原草稿编号回查")
        return res.json()

    preview = _review({"action": "preview"})
    if not preview.get("task_id"):
        if preview.get("draft_id") != draft_id or preview.get("job") != "feishu_query_records":
            raise ValueError
        print("立即执行一次，自动分配设备。请核对筛选范围。")
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        if input("输入草稿编号最后八位确认，其他输入取消：") != draft_id[-8:]:
            print("已取消，未提交")
            return
        preview = _review({"action": "confirm", "preview": preview})
    print("任务编号", preview["task_id"])


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.stdin.isatty():
        raise SystemExit("请在独立交互终端运行 python -m scripts.confirm_draft 草稿编号")
    root = Path(__file__).resolve().parents[1]
    try:
        _confirm(sys.argv[1],
                 dotenv_values(root / "scripts" / ".env", interpolate=False).get("TASKHUB_AI_URL") or "")
    except (requests.RequestException, OSError, ValueError, KeyError, TypeError, EOFError):
        raise SystemExit("请检查草稿、有效期、下游配置、网关及服务端回执，勿重复提交") from None
