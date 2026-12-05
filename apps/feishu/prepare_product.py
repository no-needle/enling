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
from doudian.publish.feishu.load import (
    DoudianFeishuLoader,
    FeishuLoadError,
    build_bitable_client,
    build_task_params_from_queue_task,
    shape_task_params_from_record,
)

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


def _tmall_feishu_env():
    """天猫商品表优先 TMALL_*；规格表可回落抖店同库 ``DOUDIAN_FEISHU_SPEC_TABLE``。"""
    # 先 tmall 再 doudian：规格表常只配在抖店包，不互相覆盖商品表 token。
    load_envs("tmall")
    load_envs("doudian")
    app_token = (
        os.getenv("TMALL_FEISHU_APP_TOKEN") or os.getenv("DOUDIAN_FEISHU_APP_TOKEN") or ""
    ).strip()
    product_table = (
        os.getenv("TMALL_FEISHU_PRODUCT_TABLE")
        or os.getenv("DOUDIAN_FEISHU_PRODUCT_TABLE")
        or ""
    ).strip()
    spec_table = (
        os.getenv("TMALL_FEISHU_SPEC_TABLE")
        or os.getenv("DOUDIAN_FEISHU_SPEC_TABLE")
        or ""
    ).strip()
    return app_token, product_table, spec_table


def _load_tmall_product(source):
    """读天猫商品行，并展开关联「属性模版表 / 规格模版」→ 上架属性 + 规格模板_list。

    对齐抖店 / 拼多多：复用 ``DoudianFeishuLoader``，不重写关联表逻辑。
    属性与规格都必须展开成功——上游软失败只会把残缺参数交给下游，
    表现为「准备成功、正式提交才爆」，与抖店 prepare 硬校验不一致。
    """
    app_token, product_table, spec_table = _tmall_feishu_env()
    if not app_token or not product_table:
        raise ValueError("缺少天猫飞书商品表配置")
    if not spec_table:
        raise ValueError(
            "缺少规格表配置（TMALL_FEISHU_SPEC_TABLE 或 DOUDIAN_FEISHU_SPEC_TABLE）"
        )
    loader = DoudianFeishuLoader(
        client=build_bitable_client(
            app_id=os.getenv("FEISHU_APP_ID"),
            app_secret=os.getenv("FEISHU_APP_SECRET"),
        ),
        app_token=app_token,
        product_table=product_table,
        spec_table=spec_table,
    )
    record_id = str(source["record_id"]).strip()
    record = loader.get_product_record(record_id)
    raw_fields = record.get("fields") if isinstance(record.get("fields"), dict) else {}
    product = shape_task_params_from_record(record)
    # shape 未收录的天猫素材列（素材主图/白底图等）原样带上，供 feishu_map 下载。
    for key in (
        "素材主图",
        "产品白底图（参考）",
        "素材压缩包",
        "素材",
        "规格参数模版表",
        # 偶发数字叶子类目，供下游跳过中文路径递归。
        "cat_id",
        "catId",
        "天猫类目ID",
        "类目ID",
        "叶子类目ID",
    ):
        if key in raw_fields and key not in product:
            product[key] = raw_fields[key]

    product = loader.ensure_product_attrs(product)
    product = loader.ensure_product_specs(product, enable_code=False)
    # 与 load_doudian_product 同口径：缺一不可，错误留在准备节点。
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
        # 业务侧 ValueError / FeishuLoadError 保留原文，便于联调。
        if isinstance(for_error, (ValueError, FeishuLoadError)):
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
