"""离线检查入口在缺少必要输入时不会访问外部服务。"""

import unittest  # 使用标准库在独立环境运行。
from unittest.mock import patch  # 模拟无凭据的测试环境。
from applications.feishu_query_records import main


class EntryTest(unittest.TestCase):
    def test_missing_input(self):
        with patch.dict(main.os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                main.run({})
