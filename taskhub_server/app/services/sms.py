"""企业验证回执的状态规则。与 HTTP、数据库分离，避免异常处理回滚冲突决定。"""


def _next_status(current: str, outcome: str) -> str:
    """只允许待确认请求接受首个结果，终态不可重开，矛盾回执统一转人工核对。"""
    if current == "pending":
        return outcome
    if current in ("verified", "manual", "denied") and current != outcome:
        return "conflict"
    return current
