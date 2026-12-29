"""通过离线输入或替换外部调用检查独立入口，不访问真实平台。"""

import unittest  # 使用标准库测试运行器，独立开发包无需安装 pytest。
from unittest.mock import patch  # 替换业务调用，检查参数传递。
from applications.feishu_kwai_video_sync import main


class EntryTest(unittest.TestCase):
    def test_duplicate(self):
        row = {"视频ID": "1", "商品ID": "2", "采集日期": "3", "视频链接": "", "商品链接": ""}
        creates, updates = main._plan([row, dict(row)], [])
        self.assertEqual((len(creates), updates), (1, []))
        with self.assertRaises(ValueError):
            main._plan([row, dict(row, 金额=1)], [])
