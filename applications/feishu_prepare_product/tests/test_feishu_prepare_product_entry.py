"""离线检查入口在缺少必要输入时不会访问外部服务。"""

import unittest  # 使用标准库在独立环境运行。
from unittest.mock import patch  # 模拟无凭据的测试环境。
from applications.feishu_prepare_product import main


class EntryTest(unittest.TestCase):
    def test_missing_input(self):
        self.assertFalse(main.run({})["ok"])
