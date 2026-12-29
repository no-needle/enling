"""通过离线输入或替换外部调用检查独立入口，不访问真实平台。"""

import unittest  # 使用标准库测试运行器，独立开发包无需安装 pytest。
from applications.pdd_publish import main


class EntryTest(unittest.TestCase):
    def test_entry(self):
        with self.assertRaises(main.PublishError):
            main._submit_flag("invalid")
