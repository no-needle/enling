"""``python -m pdd session refresh`` 的参数装配与退出码。

刷新器本身（浏览器 / 飞书 / 服务端探针）用替身顶掉：这里只验证

1. 命令把「店铺名 / --all / --force」正确翻译成一次刷新调用；
2. 结果怎么打印、退出码怎么给（0 全成功 / 1 有失败 / 2 参数互斥）；
3. ``--list-shops`` 能把「飞书店铺名 → 本地会话别名」对齐出来。

真正的刷新链路在 ``tests/test_pdd_session_refresh.py``（那里用假飞书 + 假浏览器）。
"""

# json：解析 --json 的输出。
import json
# Mock：替换刷新器与账号索引，避免单测真的开浏览器。
from unittest.mock import Mock

# pytest：fixture 与参数化。
import pytest

from pdd import cli


@pytest.fixture
def refresher(monkeypatch):
    """把真实刷新器换成可断言的替身，返回 (单店, 全量) 两个 Mock。"""
    from pdd.session import refresh as refresh_mod

    ok = {
        "ok": True,
        "shop": "哇爱旗舰店",
        "status": "refreshed",
        "cookie_count": 15,
        "checked_at": "2026-12-04T16:00:00+08:00",
        "refreshed_at": "2026-12-04T16:00:00+08:00",
    }
    single = Mock(return_value=ok)
    many = Mock(return_value=[ok])
    monkeypatch.setattr(refresh_mod, "refresh_shop", single)
    monkeypatch.setattr(refresh_mod, "refresh_all", many)
    return single, many


def test_refresh_single_shop(refresher, capsys):
    """--shop 只刷那一个店，并把 force=False 显式传下去。"""
    single, many = refresher
    assert cli.main(["session", "refresh", "--shop", "哇爱旗舰店"]) == 0
    single.assert_called_once_with("哇爱旗舰店", force=False)
    many.assert_not_called()
    out = capsys.readouterr().out
    assert "哇爱旗舰店" in out and "refreshed" in out


def test_refresh_force_passes_flag(refresher):
    """--force 要一路传到刷新器（它决定跳过本地探针、强制开浏览器）。"""
    single, _ = refresher
    assert cli.main(["session", "refresh", "--shop", "哇爱旗舰店", "--force"]) == 0
    single.assert_called_once_with("哇爱旗舰店", force=True)


def test_refresh_multiple_shops(refresher):
    """--shop 可重复：一次刷多个店，逐个调用。"""
    single, _ = refresher
    assert cli.main(["session", "refresh", "--shop", "店A", "--shop", "店B"]) == 0
    assert [c.args[0] for c in single.call_args_list] == ["店A", "店B"]


def test_refresh_all(refresher):
    """--all 走批量入口，不逐个调单店函数。"""
    single, many = refresher
    assert cli.main(["session", "refresh", "--all"]) == 0
    many.assert_called_once_with(force=False)
    single.assert_not_called()


def test_refresh_requires_shop_or_all(refresher):
    """两个都不给、或两个都给：都是参数错误（退出码 2），且不会发起刷新。"""
    single, many = refresher
    assert cli.main(["session", "refresh"]) == 2
    assert cli.main(["session", "refresh", "--shop", "店A", "--all"]) == 2
    single.assert_not_called()
    many.assert_not_called()


def test_refresh_failure_exit_code(monkeypatch):
    """刷新器返回 ok=False 时命令必须给非零退出码，否则定时脚本会当成成功。"""
    from pdd.session import refresh as refresh_mod

    monkeypatch.setattr(
        refresh_mod,
        "refresh_shop",
        Mock(return_value={"ok": False, "shop": "哇爱旗舰店", "status": "shop_not_found"}),
    )
    assert cli.main(["session", "refresh", "--shop", "哇爱旗舰店"]) == 1


def test_refresh_json_output(refresher, capsys):
    """--json 输出结构化结果，方便脚本解析 status。"""
    assert cli.main(["session", "refresh", "--shop", "哇爱旗舰店", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["status"] == "refreshed"


def test_list_shops_pairs_feishu_name_with_alias(monkeypatch, capsys):
    """--list-shops 把飞书店铺名和本地会话别名摆在一起，并标出未绑定的会话。"""
    from pdd.session import refresh as refresh_mod
    from pdd.session import store as store_mod

    monkeypatch.setattr(
        refresh_mod, "feishu_shops", Mock(return_value=["哇爱旗舰店", "哇爱母婴旗舰店"])
    )
    bound = Mock(shop_name="哇爱旗舰店", alias="哇爱-旗舰店", cookie_count=15,
                 cdp_url="http://127.0.0.1:9222")
    loose = Mock(shop_name="", alias="旧账号", cookie_count=3, cdp_url="")
    store = Mock(list_accounts=Mock(return_value=[bound, loose]))
    monkeypatch.setattr(store_mod, "AccountStore", Mock(return_value=store))

    assert cli.main(["session", "refresh", "--list-shops"]) == 0
    out = capsys.readouterr().out
    assert "哇爱旗舰店" in out and "哇爱-旗舰店" in out
    assert "哇爱母婴旗舰店" in out and "未导入" in out
    assert "旧账号" in out
