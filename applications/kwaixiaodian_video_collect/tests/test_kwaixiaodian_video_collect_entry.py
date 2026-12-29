"""通过离线输入或替换外部调用检查独立入口，不访问真实平台。"""

import unittest  # 使用标准库测试运行器，独立开发包无需安装 pytest。
from unittest.mock import patch  # 替换业务调用，检查参数传递。
from applications.kwaixiaodian_video_collect import main


class EntryTest(unittest.TestCase):
    def test_entry(self):
        with self.assertRaises(ValueError):
            main.run({})
