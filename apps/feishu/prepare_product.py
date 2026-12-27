"""飞书商品准备应用。按平台构建商品参数，素材下载由下游处理。"""

# os 与 Path 用于读取当前设备上的飞书配置。
import os
# re 限定链接编号字符，避免将任务中的引号等拼入飞书筛选公式。
import re
from pathlib import Path

# python-dotenv 读取配置文件；requests 提供 HTTP 异常类型。
from dotenv import dotenv_values
from requests import exceptions

from apps.registry import register
from common.feishu.auth import FeishuApiError
from doudian.publish.feishu.load import FeishuLoadError, DoudianFeishuLoader, build_bitable_client, build_task_params_from_queue_task

JOB_NAME = "feishu_prepare_product"


class _MissingProduct(Exception):
    """区分主表记录失效与关联表查询失败，只允许已核实的历史商品跳过发布。"""


def _check_history(loader, config, source):
    # 归档会重新生成 record_id。仅在已知主表使用配套历史表，其他部署可显式指定。
    table = config.get("DOUDIAN_FEISHU_PRODUCT_HISTORY_TABLE")
    if not table and loader.product_table == "tblHTAV9ejOGUVkk":
        table = "tbl7idgq8WjcB7to"
    link, channel, shop = (str(source.get(k) or "").strip() for k in ("link_no", "channel", "shop"))
    if not table or not channel or not shop or not re.fullmatch(r"[a-zA-Z0-9_-]+", link):
        return False
    rows = loader.client.list_records(
        loader.app_token, table, filter=f'CurrentValue.[链接编号] = "{link}"', max_pages=None
    )
    # 同一编号有多行时无法确定是哪次上架，不能靠取第一行自动判定。
    if len(rows) != 1:
        return False
    fields = rows[0].get("fields") or {}
    return (
        fields.get("链接编号") == link
        and fields.get("销售渠道") == channel
        and fields.get("销售店铺") in (shop, f"{shop}_{channel}")
        and fields.get("上架状态") == "已上架"
        and bool(re.fullmatch(r"[1-9][0-9]*", str(fields.get("商品ID"))))
    )


def load_doudian_product(source):
    root = Path(__file__).resolve().parents[2]
    config = {**dotenv_values(root / ".env"), **dotenv_values(root / "doudian" / ".env"), **os.environ}
    loader = DoudianFeishuLoader(
        client=build_bitable_client(app_id=config.get("FEISHU_APP_ID"), app_secret=config.get("FEISHU_APP_SECRET")),
        app_token=config.get("DOUDIAN_FEISHU_APP_TOKEN"),
        product_table=config.get("DOUDIAN_FEISHU_PRODUCT_TABLE"),
        spec_table=config.get("DOUDIAN_FEISHU_SPEC_TABLE"),
    )
    try:
        product = build_task_params_from_queue_task(source, loader=loader)
    except FeishuLoadError as exc:
        # 属性表和规格表也可能返回同一业务码，只有商品主记录不存在时才查历史。
        cause = exc.__cause__
        if not (str(exc).startswith("读上架商品失败:") and isinstance(cause, FeishuApiError)
                and str(cause.code) == "1254043"):
            raise
        raise _MissingProduct(_check_history(loader, config, source)) from exc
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
    except _MissingProduct as exc:
        if exc.args[0]:
            return {"ok": True, "report": {"skipped": True, "skip_reason": "飞书历史表确认商品已上架，跳过重复发布"}}
        return {"ok": False, "retryable": False, "error": "飞书主表记录不存在（1254043），历史表未能确认已上架，请核对链接编号和记录 ID"}
    except Exception as exc:
        retryable, error = describe_prepare_error(exc)
        return {"ok": False, "retryable": retryable, "error": error}
    return {"ok": True, "task_param": product}


register(JOB_NAME, run, replace=True)
