"""拼多多写操作前的租约检查。手工任务没有调度租约，沿用原运行方式。"""

# contextmanager 负责安装与恢复检查器，ContextVar 使并行店铺互不借用租约。
from contextlib import contextmanager
from contextvars import ContextVar

_checks = ContextVar("pdd_publish_lease_checks", default=())


@contextmanager
def _guard_lease(check):
    """注册当前任务的检查；子队列还必须保有父调度任务的租约。"""
    token = _checks.set((*_checks.get(), check))
    try:
        yield
    finally:
        _checks.reset(token)


class _LeaseLost(RuntimeError):
    """失去当前批次的所有权，终止后续写入。"""


def _check_lease():
    """平台写入之前检查租约。失主时抛错，由任务入口停止进一步写入。"""
    # 调度租约在 common 里。这里再跑商品队列自己登记的检查。
    from common.taskhub.lease import LeaseLost, ensure_lease

    try:
        ensure_lease()
    except LeaseLost as exc:
        raise _LeaseLost(str(exc)) from exc
    for check in _checks.get():
        try:
            check()
        except Exception as exc:
            raise _LeaseLost("任务租约无法确认，停止写入") from exc
