"""独立开发包离线测试。用标准库模拟发布边界，不连接平台、飞书、网关或数据库。"""

import unittest  # 干净环境也能直接执行测试，不强制安装 pytest。
from unittest.mock import patch  # 只替换实际发布调用，保留参数校验和回执转换。

from applications.doudian_publish.src import publish


class PublishTests(unittest.TestCase):
    def test_prepared(self):
        """组合任务中顶层记录编号应补入副本，不能污染上游结果。"""
        product = {"链接编号": "demo"}
        with patch.object(publish, "publish_from_task_params", return_value={"block": []}) as submit:
            result = publish.run({"prepared_upstream_task_id": "upstream", "task_param": product,
                                  "record_id": "recDemo", "do_submit": False, "ensure_login": False,
                                  "update_feishu": False, "write_db": False, "_defer_doudian_review": True})
        self.assertTrue(result["report"]["dry_run"])
        self.assertEqual(submit.call_args.args[0]["记录id"], "recDemo")
        self.assertNotIn("记录id", product)
        self.assertFalse(submit.call_args.kwargs["do_submit"])
        self.assertFalse(publish.defer_review.get())

    def test_already_published(self):
        """命中真实防重判断，连浏览器也不应启动。"""
        with patch.object(publish.auto, "DoudianPublishBrowser", side_effect=AssertionError):
            result = publish.run({"mode": "once", "do_submit": False, "update_feishu": False,
                                  "task_params": {"上架状态": "已上架"}})
        self.assertTrue(result["report"]["skipped"])

    def test_missing_product(self):
        with self.assertRaises(publish.AutoPublishError):
            publish.run({"mode": "once", "do_submit": False})

    def test_legacy_queue(self):
        """旧任务即便携带商品编号，也不能意外触发一次上架。"""
        with self.assertRaisesRegex(publish.AutoPublishError, "已下线"):
            publish.run({"mode": "loop", "record_id": "test"})


class DeliveryPolicyTest(unittest.TestCase):
    """应用自己的时效策略只处理缺省值，不能覆盖商品明确要求。"""

    def test_product_overrides_default(self):
        from applications.doudian_publish.src import policies
        self.assertEqual(policies._stock_delivery_days({"发货时效": 1}), "1")
        self.assertEqual(policies._stock_delivery_days({}), policies.DEFAULT_DELIVERY_DAYS)
