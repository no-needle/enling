"""多账号并发消费：run_multi_account_loop 的线程模型与隔离性（不打外网）。

用假的 publish_fn_factory + 假 hub，确认：
- 每个账号拿到自己的上架函数（不会串号）
- 一个账号抛错不影响另一个
- 汇总结构包含两个账号的报告
"""

from __future__ import annotations

import pytest

from pdd import queue as Q


class FakeHub:
    """按 shop 分发任务的假网关，模拟两个店铺各自的队列。"""

    def __init__(self, tasks_by_shop: dict[str, list[dict]]) -> None:
        self.tasks_by_shop = {k: list(v) for k, v in tasks_by_shop.items()}
        self.acked: list[tuple[str, bool]] = []

    def take_task(self, channel: str, shop: str, consumer: str, wait_seconds: float = 5):
        bucket = self.tasks_by_shop.get(shop) or []
        return bucket.pop(0) if bucket else None

    def ack_task(self, task: dict, ok: bool = True, error: str = "", **kw):
        self.acked.append((task.get("record_id"), ok))
        return {"ok": True}


def test_multi_account_runs_each_alias_with_own_publish(monkeypatch: pytest.MonkeyPatch):
    shops = {"哇爱旗舰店": [{"record_id": "r1"}], "哇爱二店": [{"record_id": "r2"}]}
    hubs = {shop: FakeHub(shops) for shop in shops}

    # run_queue_loop 内部会建 TaskHubClient；这里替换成按 shop 返回假 hub
    import common.taskhub as taskhub_mod

    class HubFactory(FakeHub):
        pass

    real_loop = Q.run_queue_loop
    seen: list[str] = []

    def fake_loop(**kwargs):
        shop = kwargs.get("shop")
        seen.append(shop)
        hub = hubs[shop]
        # 直接复用真实循环，但注入假 hub 与假上架函数
        return real_loop(client=hub, **{k: v for k, v in kwargs.items() if k != "client"})

    monkeypatch.setattr(Q, "run_queue_loop", fake_loop)

    def factory(alias: str):
        def publish(task, options=None, **kw):
            return {"ok": True, "goods_id": f"g-{alias}", "record_id": task.get("record_id")}
        return publish

    # 飞书取数/回写也跳过（loader 里会打外网）
    import pdd.publish.feishu as feishu_mod

    monkeypatch.setattr(feishu_mod, "load_task_params", lambda rid, **kw: (rid, {"商品标题": "x"}))
    monkeypatch.setattr(feishu_mod, "write_publish_result", lambda rid, report, **kw: {"ok": True})

    result = Q.run_multi_account_loop(
        [
            {"alias": "哇爱-旗舰店", "shop": "哇爱旗舰店"},
            {"alias": "哇爱-二店", "shop": "哇爱二店"},
        ],
        exit_when_empty=True,
        max_tasks=1,
        publish_fn_factory=factory,
    )

    assert result["ok"] is True
    assert set(seen) == {"哇爱旗舰店", "哇爱二店"}
    by_alias = result["accounts"]
    assert by_alias["哇爱-旗舰店"]["reports"][0]["goods_id"] == "g-哇爱-旗舰店"
    assert by_alias["哇爱-二店"]["reports"][0]["goods_id"] == "g-哇爱-二店"


def test_multi_account_isolates_failure(monkeypatch: pytest.MonkeyPatch):
    def factory(alias: str):
        def publish(task, options=None, **kw):
            if alias == "坏号":
                raise RuntimeError("boom")
            return {"ok": True}
        return publish

    monkeypatch.setattr(
        Q,
        "run_queue_loop",
        lambda **kwargs: [
            {"ok": kwargs["publish_fn"]({"record_id": "r"}, options=None).get("ok")}
        ],
    )

    result = Q.run_multi_account_loop(
        [{"alias": "好号", "shop": "s1"}, {"alias": "坏号", "shop": "s2"}],
        exit_when_empty=True,
        publish_fn_factory=factory,
    )
    assert result["ok"] is False
    assert result["accounts"]["好号"]["ok"] is True
    assert "boom" in result["accounts"]["坏号"]["error"]


def test_multi_account_requires_alias():
    with pytest.raises(Q.PddQueueError):
        Q.run_multi_account_loop([{"shop": "无别名店铺"}])
    with pytest.raises(Q.PddQueueError):
        Q.run_multi_account_loop([])
