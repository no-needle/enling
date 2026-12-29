"""通过离线输入或替换外部调用检查独立入口，不访问真实平台。"""

import unittest  # 使用标准库测试运行器，独立开发包无需安装 pytest。
from applications.bianjie_goods_overview import main


class EntryTest(unittest.TestCase):
    def test_entry(self):
        self.assertEqual(main._business_date({"business_date": "2030-01-01"}), "2030-01-01")
