"""商品主表读取、历史归档核验和错误分类。任务回执由各调用方决定。"""

import os  # 读取公共飞书应用身份，商品表单独读取。
import re  # 限定用于飞书筛选的链接编号字符。
# requests 用于区分飞书临时网络错误与业务拒绝。
from requests import exceptions

from domains.product.settings import product_settings
from taskhub_feishu.auth import FeishuApiError
from .load import FeishuLoadError, DoudianFeishuLoader, build_bitable_client, build_task_params_from_queue_task



class MissingProduct(Exception):
    """区分主表记录失效与关联表查询失败，只允许已核实的历史商品跳过发布。"""


def _check_history(loader, config, source):
    # 归档会重新生成 record_id。仅在已知主表使用配套历史表，其他部署可显式指定。
    table = config.get("PRODUCT_HISTORY_TABLE")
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


def load_product(source, *, client_factory=build_bitable_client):

    config = product_settings()
    loader = DoudianFeishuLoader(
        client=client_factory(app_id=os.getenv("FEISHU_APP_ID"), app_secret=os.getenv("FEISHU_APP_SECRET")),
        app_token=config.get("APP_TOKEN"),
        product_table=config.get("PRODUCT_TABLE"),
        spec_table=config.get("SPEC_TABLE"),
    )
    try:
        product = build_task_params_from_queue_task(source, loader=loader)
    except FeishuLoadError as exc:
        # 属性表和规格表也可能返回同一业务码，只有商品主记录不存在时才查历史。
        cause = exc.__cause__
        if not (str(exc).startswith("读上架商品失败:") and isinstance(cause, FeishuApiError)
                and str(cause.code) == "1254043"):
            raise
        raise MissingProduct(_check_history(loader, config, source)) from exc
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
