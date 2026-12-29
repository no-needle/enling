"""离线验证下游只转交同步任务，不触发平台采集。"""
from unittest import TestCase  # 使用标准库运行独立工程测试。
from unittest.mock import patch  # 隔离真实数据库和飞书。

from applications.pdd_daily_feishu_sync import main


class EntryTest(TestCase):
    def test_dispatch(self):
        with patch.object(main, "run_daily_feishu_sync", return_value={"ok": True}) as sync:
            self.assertTrue(main.run({"batch_id": "demo"})["ok"])
            sync.assert_called_once_with({"batch_id": "demo"})
