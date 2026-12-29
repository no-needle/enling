"""通过离线输入或替换外部调用检查独立入口，不访问真实平台。"""

import unittest  # 使用标准库测试运行器，独立开发包无需安装 pytest。
from unittest.mock import patch  # 替换业务调用，检查参数传递。
from applications.pdd_crawler import main


class EntryTest(unittest.TestCase):
    def test_entry(self):
        with patch("domains.pdd_profit.job.run_collection_job", return_value={"ok": True}) as call:
            self.assertTrue(main.run({"day": "example"})["ok"])
            call.assert_called_once_with({"day": "example"})

    def test_offline(self):
        # 空任务应能在没有店铺凭据、发布模块和数据库的独立环境下通过。
        self.assertEqual(main.run({})["status"], "idle")
