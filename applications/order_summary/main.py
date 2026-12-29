"""用整数分汇总订单，避免浮点金额累加误差。"""


def run(ctx):
    amounts = ctx.params.get("amounts", [])
    if not isinstance(amounts, list) or any(type(n) is not int for n in amounts):
        return {"ok": False, "error": "请传入整数金额列表，单位为分"}
    return {"ok": True, "count": len(amounts), "total_cents": sum(amounts)}
