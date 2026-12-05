"""飞书商品准备应用。按平台构建商品参数，素材下载由下游处理。"""

# os 与 Path 用于读取当前设备上的飞书配置。
import os
from pathlib import Path

# python-dotenv 读取配置文件；requests 提供 HTTP 异常类型。
from dotenv import dotenv_values
from requests import exceptions

from apps.registry import register
from common.feishu.auth import FeishuApiError
from doudian.publish.feishu.load import DoudianFeishuLoader, build_bitable_client, build_task_params_from_queue_task

JOB_NAME = "feishu_prepare_product"


def load_doudian_product(source):
    root = Path(__file__).resolve().parents[2]
    config = {**dotenv_values(root / ".env"), **dotenv_values(root / "doudian" / ".env"), **os.environ}
    loader = DoudianFeishuLoader(
        client=build_bitable_client(app_id=config.get("FEISHU_APP_ID"), app_secret=config.get("FEISHU_APP_SECRET")),
        app_token=config.get("DOUDIAN_FEISHU_APP_TOKEN"),
        product_table=config.get("DOUDIAN_FEISHU_PRODUCT_TABLE"),
        spec_table=config.get("DOUDIAN_FEISHU_SPEC_TABLE"),
    )
    product = build_task_params_from_queue_task(source, loader=loader)
    if not product.get("上架属性") or not product.get("规格模板_list"):
        raise ValueError("商品缺少上架属性或规格")
    return product


def describe_prepare_error(error):
    """检查包装异常的原始业务码，只对临时性错误做退避重试。"""
    for_error = error
    while for_error is not None:
        if isinstance(for_error, FeishuApiError):
            code = for_error.code
            if code is not None:
                return str(code) in {"1254290", "1255001", "1255002", "1255040"}, f"飞书查询失败（业务码 {code}）"
        if isinstance(for_error, exceptions.HTTPError) and for_error.response is not None:
            status = for_error.response.status_code
            return status == 429 or status >= 500, f"飞书查询失败（HTTP {status}）"
        if isinstance(for_error, (exceptions.ConnectionError, exceptions.Timeout)):
            return True, "飞书连接异常或超时"
        for_error = for_error.__cause__
    return False, f"飞书参数不完整或配置有误（{type(error).__name__}）"


def run(payload):
    """返回可直接映射到下游的 task_param，临时异常交由网关安排重试。

    **统一走抖音的准备流程**（2026-12-05 改）
    ----------------------------------------
    抖音 / 拼多多 / 天猫 共用同一份「准备产物」：``build_task_params_from_queue_task``
    产出的 ``素材附件 / 选择素材 / 规格模板_list / 上架属性 / 链接长标题 / 完整类目``。
    下游各平台自己把它翻译成上架字段（pdd 侧见 ``pdd/publish/taskparam.py`` 的
    ``normalize_doudian_task``），不再各写一套飞书取数。

    **素材不在这里下载**：抖店原流程本来就只取数（``doudian/publish/feishu/load.py``
    里没有 ``prepare_product_assets``），素材放到上架阶段拉——这样准备任务跑得快、
    不会重复下载 20MB 的 zip，也不会出现「A 机解压、B 机上架找不到图」。
    """
    source = payload.get("source", payload)
    if not isinstance(source, dict) or not str(source.get("record_id") or "").strip():
        return {"ok": False, "error": "缺少飞书 record_id"}
    try:
        product = load_doudian_product(source)
    except Exception as exc:
        retryable, error = describe_prepare_error(exc)
        return {"ok": False, "retryable": retryable, "error": error}
    return {"ok": True, "task_param": product}


register(JOB_NAME, run, replace=True)
