"""抖店和天猫共用的 Playwright 输入与操作间隔。"""

# random.uniform 选择秒数，time.sleep 在一次完整界面操作成功后暂停。
import random
import time


def rpa_action(action, *args, **kwargs):
    """执行一次界面操作，成功后等待 2–4 秒并返回原结果。"""
    result = action(*args, **kwargs)
    time.sleep(random.uniform(2, 4))
    return result


def rpa_type(locator, text, *, timeout):
    """清空目标输入框后逐字符键入，整次填写结束后等待 2–4 秒。"""
    # Playwright 的定位器会聚焦目标。逐字符输入能触发表单依赖的键盘与 input 事件。
    locator.press("ControlOrMeta+a", timeout=timeout)
    locator.press("Backspace", timeout=timeout)
    if text:
        return rpa_action(locator.press_sequentially, str(text), delay=75, timeout=timeout)
    time.sleep(random.uniform(2, 4))
