"""验证公共浏览器操作逐字符输入，并在一次完整动作后等待。"""

# pytest 用于验证失败动作不会被报告为成功。
import pytest

from taskhub_browser import rpa


def test_type_clears_and_types_once_then_pauses(monkeypatch):
    events = []
    monkeypatch.setattr(rpa.random, "uniform", lambda low, high: (low + high) / 2)
    monkeypatch.setattr(rpa.time, "sleep", lambda delay: events.append(("wait", delay)))

    class Locator:
        def press(self, key, *, timeout):
            events.append((key, timeout))

        def press_sequentially(self, text, *, delay, timeout):
            events.append((text, delay, timeout))

    rpa.rpa_type(Locator(), "示例12", timeout=8000)
    assert events == [
        ("ControlOrMeta+a", 8000), ("Backspace", 8000),
        ("示例12", 75, 8000), ("wait", 3),
    ]


def test_action_keeps_return_value_and_does_not_pause_after_failure(monkeypatch):
    pauses = []
    monkeypatch.setattr(rpa.random, "uniform", lambda low, high: high)
    monkeypatch.setattr(rpa.time, "sleep", pauses.append)

    def fails():
        raise ValueError("操作失败")

    assert rpa.rpa_action(lambda: "结果") == "结果"
    with pytest.raises(ValueError, match="操作失败"):
        rpa.rpa_action(fails)
    assert pauses == [4]
