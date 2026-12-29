"""通过离线输入或替换外部调用检查独立入口，不访问真实平台。"""

import unittest  # 使用标准库测试运行器，独立开发包无需安装 pytest。
from unittest.mock import patch  # 替换业务调用，检查参数传递。
from applications.feishu_kwai_delivery_check import main


class EntryTest(unittest.TestCase):
    def test_delivery_window(self):
        row = {"达人ID": "A", "商品ID": "P", "发布日期": 1700000000000, "视频ID": "1", "视频链接": "url"}
        order = {"record_id": "R", "fields": {"达人ID": "A", "商品ID": "P", "订单审核时间": "1700000000000",
                                             "平台": "快手", "交付状态": "待交付"}}
        creates, updates = main._plan([row], [order])
        self.assertEqual((creates, len(updates)), ([], 1))
        row["发布日期"] += 31 * 86400000
        self.assertEqual(main._plan([row], [order]), ([], []))
