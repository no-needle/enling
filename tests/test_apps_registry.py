"""apps 注册表与 doudian_publish payload 形状（不连外网）。"""

from __future__ import annotations

import pytest

from apps.registry import (
    JOBS,
    JobRegistryError,
    ensure_builtin_jobs_loaded,
    get_job,
    list_jobs,
    run_job,
)


def test_builtin_doudian_publish_registered():
    ensure_builtin_jobs_loaded()
    assert "doudian_publish" in list_jobs()
    assert callable(get_job("doudian_publish"))
    assert "tmall_publish" in list_jobs()
    assert callable(get_job("tmall_publish"))


def test_unknown_job():
    ensure_builtin_jobs_loaded()
    with pytest.raises(JobRegistryError, match="未知任务"):
        get_job("no_such_job_xyz")


def test_run_job_once_requires_task_params():
    ensure_builtin_jobs_loaded()
    from doudian.publish.auto import AutoPublishError

    with pytest.raises(AutoPublishError, match="task_params"):
        run_job("doudian_publish", {"mode": "once"})


def test_cli_help():
    from apps.doudian_publish import build_parser

    p = build_parser()
    args = p.parse_args(["--task-params-file", "x.json", "--dry-run"])
    assert args.task_params_file == "x.json"
    assert args.dry_run is True


def test_doudian_new_queue_reference_loads_feishu_before_publish(monkeypatch):
    from apps import doudian_publish

    def build(source):
        assert source == {
            "task_id": "old-1", "record_id": "rec1", "link_no": "L1",
            "channel": "抖音", "shop": "店A",
        }
        return {"记录id": "rec1", "链接编号": "L1", "销售店铺": "飞书旧店铺", "销售渠道": "旧渠道"}

    def publish(product, **options):
        assert product["记录id"] == "rec1"
        assert product["shop"] == product["销售店铺"] == "店A"
        assert product["销售渠道"] == "抖音"
        assert options["shop"] == "店A"
        assert options["do_submit"] is False
        assert options["login_phone"] == "19100000002"
        return {"block": []}

    monkeypatch.setattr(doudian_publish, "load_envs", lambda *args: None)
    monkeypatch.setattr("doudian.publish.feishu.load.build_task_params_from_queue_task", build)
    monkeypatch.setattr(doudian_publish, "publish_from_task_params", publish)
    result = doudian_publish.run({
        "mode": "once", "source_task_id": "old-1", "record_id": "rec1",
        "shop": "外层旧店铺", "_worker_device_id": "box-b",
        "shop_info": {"name": "店A", "channel": "抖音", "accounts": [
            {"account_name": "13900000001", "enabled": True, "login_device_ids": ["box-a"]},
            {
                "account_name": "运营B",
                "phone": "19100000002",
                "login_id": "19100000002",
                "enabled": True,
                "login_device_ids": ["box-b"],
            },
        ]}, "run_device_id": ["box-a", "box-b"],
        "task_param": {"link_no": "L1"}, "do_submit": False,
        "account_name": "运营B",
    })
    assert result["ok"]


def test_doudian_new_full_business_object_is_passed_to_publish(monkeypatch):
    from apps import doudian_publish

    business = {"销售店铺": "店A", "商品名称": "样品", "规格模板_list": {"颜色": ["红色"]}}

    def publish(product, **options):
        assert product == business
        assert options["shop"] == "店A"
        return {"block": []}

    monkeypatch.setattr(doudian_publish, "publish_from_task_params", publish)
    assert doudian_publish.run({"shop": "店A", "task_param": business})["ok"]


def test_doudian_login_rejects_ambiguous_accounts():
    from apps.doudian_publish import AutoPublishError, _task_login_phone

    accounts = {"accounts": [
        {"account_name": "13900000001", "enabled": True, "login_device_ids": ["box-a"]},
        {"account_name": "13900000002", "enabled": True, "login_device_ids": ["box-a"]},
    ]}
    with pytest.raises(AutoPublishError, match="唯一"):
        _task_login_phone({"_worker_device_id": "box-a"}, accounts)
    assert _task_login_phone(
        {"_worker_device_id": "box-a", "account_name": "13900000002"}, accounts,
    ) == "13900000002"


def test_prepared_doudian_task_uses_one_business_payload(monkeypatch):
    from apps import doudian_publish

    product = {"记录id": "rec1", "上架属性": {"品牌": "示例"}, "规格模板_list": {"颜色": ["红"]}}
    def publish(params, **options):
        assert params == product
        return {"block": []}
    monkeypatch.setattr(doudian_publish, "publish_from_task_params", publish)
    assert doudian_publish.run({
        "mode": "once", "shop": "店A", "source_task_id": "old-1",
        "prepared_upstream_task_id": "prep-1", "task_param": product,
    })["ok"]


def test_repeat_publish_uses_prepared_record_and_defaults_to_submit(monkeypatch):
    from apps import doudian_publish

    # force_republish / do_submit 只认顶层；误写进 task_param 的也会被剔除。
    product = {
        "记录id": "rec-correct",
        "链接编号": "飞书编号",
        "上架状态": "已上架",
        "do_submit": False,
        "force_republish": False,
    }

    def publish(params, **options):
        assert params["记录id"] == "rec-correct"
        assert params["上架状态"] == "待上架"
        assert "do_submit" not in params
        assert "force_republish" not in params
        # 未写顶层 do_submit → 默认正式提交；force_republish 不强制试跑。
        assert options["do_submit"] is True
        return {"block": [], "商品ID": "123"}

    monkeypatch.setattr(doudian_publish, "publish_from_task_params", publish)
    assert doudian_publish.run({
        "shop": "店A",
        "link_no": "旧队列编号",
        "task_param": product,
        "prepared_upstream_task_id": "prep-1",
        "force_republish": True,
    })["ok"]
    assert product["上架状态"] == "已上架"


def test_task_param_run_flags_are_ignored(monkeypatch):
    """task_param 内的 do_submit/force_republish 不生效；仅顶层 false 才试跑。"""
    from apps import doudian_publish

    product = {
        "记录id": "rec1",
        "上架属性": {"品牌": "示例"},
        "do_submit": True,
        "force_republish": True,
    }

    def publish(params, **options):
        assert "do_submit" not in params
        assert "force_republish" not in params
        assert options["do_submit"] is False
        return {"block": []}

    monkeypatch.setattr(doudian_publish, "publish_from_task_params", publish)
    assert doudian_publish.run({
        "shop": "店A",
        "task_param": product,
        "do_submit": False,
        "force_republish": True,
    })["ok"]
