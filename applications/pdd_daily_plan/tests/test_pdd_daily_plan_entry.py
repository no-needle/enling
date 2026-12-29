"""通过离线输入或替换外部调用检查独立入口，不访问真实平台。"""

import unittest  # 使用标准库测试运行器，独立开发包无需安装 pytest。
from unittest.mock import Mock  # 替换业务调用，检查参数传递。
from applications.pdd_daily_plan import main


class EntryTest(unittest.TestCase):
    def test_entry(self):
        from applications.pdd_daily_plan.src.workflow import run_daily_plan
        client = Mock()
        row = {"fields": {"是否启用": True, "店铺ID": "shop", "采集范围": ["全店托管"]}}
        client.list_records.return_value = [row, row]
        result = run_daily_plan({"run_id": "demo", "run_date": "2026-01-01"}, client=client)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(len({item["unit_key"] for item in result["items"]}), 2)
        self.assertEqual(main.run({"run_date": "bad"})["status"], "invalid_payload")
