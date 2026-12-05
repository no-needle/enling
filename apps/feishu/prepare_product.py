"""飞书商品准备应用。按平台构建商品参数，素材下载由下游处理。"""

# os 与 Path 用于读取当前设备上的飞书配置。
import os
from pathlib import Path

# python-dotenv 读取配置文件；requests 提供 HTTP 异常类型。
from dotenv import dotenv_values
from requests import exceptions

from apps.registry import register
from common.envload import load_envs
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


def _load_tmall_product(source):
    """按记录 ID 读取天猫商品，只提取飞书字段用于下游任务。"""
    load_envs("tmall")
    app_token = os.getenv("TMALL_FEISHU_APP_TOKEN")
    table = os.getenv("TMALL_FEISHU_PRODUCT_TABLE")
    if not app_token or not table:
        raise ValueError("缺少天猫飞书商品表配置")
    client = build_bitable_client(
        app_id=os.getenv("FEISHU_APP_ID"), app_secret=os.getenv("FEISHU_APP_SECRET"),
    )
    data = client.get_record(app_token, table, str(source["record_id"]).strip())
    fields = (data.get("record") or {}).get("fields")
    if not isinstance(fields, dict):
        raise ValueError("飞书返回的天猫商品缺少字段对象")
    return fields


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
        # 业务侧 ValueError（缺表配置等）保留原文，便于联调，勿压成泛化类名。
        if isinstance(for_error, ValueError):
            msg = str(for_error).strip()
            if msg:
                return False, msg
        for_error = for_error.__cause__
    return False, f"飞书参数不完整或配置有误（{type(error).__name__}）"


def run(payload):
    """返回可直接映射到下游的 task_param，临时异常交由网关安排重试。"""
    platform = str(payload.get("platform") or "").strip()
    source = payload.get("source", payload)
    if not isinstance(source, dict) or not str(source.get("record_id") or "").strip():
        return {"ok": False, "error": "缺少飞书 record_id"}
    try:
        if platform in ("doudian", "抖音", "抖店"):
            product = load_doudian_product(source)
        elif platform in ("pdd", "拼多多"):
            from pdd.publish.feishu import load_task_params

            load_envs("pdd")
            # with_assets=True：拼多多上架（pdd.publish.pipeline）直接吃「主图 / 详情图 /
            # 图片目录」这些本地路径，缺图会在下游报「task_params 里没有主图/详情图」。
            # 所以准备节点就把素材 zip 下载解压好（默认落 pdd/.tmp/assets），
            # 让下游任务拿到现成图源，而不是在执行机上再补一次取数。
            _, product = load_task_params(source["record_id"], with_assets=True)
            # 类目 ID 必须在准备阶段补齐：pdd 保存草稿要 cat_id/cat_ids，
            # 而飞书「完整类目」只有文本（形如 A>B>C 或 A/B/C）。
            # pdd.category 的本地映射能把末级类目名换成平台类目 ID；
            # 不补的话下游会在 save 阶段被平台拒成「分类不能为空」。
            from pdd.category import cat_ids_for

            for key in ("完整类目", "渠道类目", "三级类目"):
                ids = cat_ids_for(product.get(key))
                if ids:
                    product["cat_id"] = ids[-1]
                    product["cat_ids"] = ids
                    break
        elif platform in ("tmall", "天猫"):
            product = _load_tmall_product(source)
        else:
            return {"ok": False, "error": "该平台尚未配置飞书商品转换"}
    except Exception as exc:
        retryable, error = describe_prepare_error(exc)
        return {"ok": False, "retryable": retryable, "error": error}
    return {"ok": True, "task_param": product}


register(JOB_NAME, run, replace=True)
