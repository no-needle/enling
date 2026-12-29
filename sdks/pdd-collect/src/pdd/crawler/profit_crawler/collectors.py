"""拼多多利润采集器。

稳定成本推广与全店托管复用拼多多商品营销接口：
- 列表：``/mms-gateway/venus/api/goods/promotion/v3/list``，按 ``scenesMode`` 区分
  稳定成本（1）与全店托管（3）；接口返回的金额/比例通常是 ``{value, unit}`` 对象，
  这里统一抽取为十进制字符串原值，便于后续写入 JSON 和下游换算。
- 全店托管汇总：计划信息取预算/目标投产比，``queryRangeReport`` 取花费、净交易额、
  实际净投产比和净成交笔数。

商品总成交明细来自 mms 的商品数据页接口；原始响应中的指标被替换成私用区
字符，需配合 ``BrowserMarketingClient.decode_product_text`` 把动态字体还原为
数字，同时保留原始行和全量解码字段。所有网络请求通过注入的适配器方法或
``request`` 回调执行，便于单测和复用登录态；采集器不负责 Cookie 或数据库事务。
"""

# abc：标准库抽象基类，约束所有采集器提供统一 collect 入口。
from abc import ABC, abstractmethod
# datetime：按北京时间判断业务日期是否为当天，并计算当天报表的小时上限。
from datetime import datetime, timedelta, timezone
# re：标准库正则，校验解码后的访客数/转化率不再包含未知伪装字符。
import re
# typing：标准库类型标注；Iterable 描述可选的数据类型集合。
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

from .models import CollectionTask, ProfitRecord

# 真实抓包确认的商品营销域名/接口路径；PddClient._url 支持直接传完整 URL。
MARKETING_BASE = "https://yingxiao.pinduoduo.com"
PROMOTION_LIST_URL = MARKETING_BASE + "/mms-gateway/venus/api/goods/promotion/v3/list"
PLAN_INFO_URL = MARKETING_BASE + "/mms-gateway/venus/api/goods/promotion/smart/promotion/v3/info"
RANGE_REPORT_URL = MARKETING_BASE + "/mms-gateway/poseidon/api/report/queryRangeReport"
PROMOTION_REFERER = MARKETING_BASE + "/goods/promotion/list?msfrom=mms_sidenav"

# 商品数据页真实抓包确认的 mms 接口；每次页面刷新都会下发新的动态数字字体。
PRODUCT_ORIGIN = "https://mms.pinduoduo.com"
PRODUCT_DETAIL_ROUTE = "/sydney/api/goodsDataShow/queryGoodsDetailVOListV2ForMMS"
PRODUCT_DETAIL_URL = PRODUCT_ORIGIN + PRODUCT_DETAIL_ROUTE
_PRODUCT_REQUIRED_FIELDS = ("goodsId", "goodsUv", "goodsVcr")
_PRODUCT_COUNT_PATTERN = re.compile(r"^(?:0|[1-9]\d*)(?:,\d{3})*$")
_PRODUCT_RATE_PATTERN = re.compile(r"^(?:\d[\d,]*(?:\.\d+)?|\.\d+)%?$")
_PRIVATE_USE_PATTERN = re.compile(r"[\ue000-\uf8ff]")
# 报表接口的 endDayHour 是 0..23 的整点闭区间；北京时间与业务日期口径保持一致。
# 日报只比较当前北京时间，固定东八区可兼容没有 IANA 时区库的 Windows Worker。
_BEIJING_TZ = timezone(timedelta(hours=8))

# 对齐营销页面公开前端枚举（apiDefinition 模块的 $O 与 9778 状态表）。
# 列表响应同时带 adStatus 与 adStatusForMms；两者并非总相同，例如审核驳回是
# adStatus=25 / adStatusForMms=6，因此展示文案优先用 adStatusForMms。
STATUS_LABELS = {
    0: "不限",
    1: "推广中",
    2: "手动暂停",
    3: "商品售罄",
    4: "商品下架",
    5: "审核中",
    6: "审核驳回",
    7: "到达日限额",
    8: "余额不足",
    9: "推广受限",
    11: "规则暂停",
    12: "未缴纳保证金",
    14: "系统暂停-投放未开始",
    15: "系统暂停-投放已结束",
    21: "系统暂停",
    25: "审核驳回",
    27: "到达周限额",
}


def _marketing_headers(endpoint: str) -> Optional[Dict[str, str]]:
    """构造营销域名请求的同源 Origin / 营销页 Referer。

    ``PddClient._default_headers`` 默认按 mms 域生成 ``Origin``，而注入本地
    ``anti-content`` 时还会把 ``Referer`` 覆盖为 mms 类目页。营销接口位于
    ``yingxiao.pinduoduo.com``，浏览器实际发出的是同源请求；沿用 mms 的
    Origin/Referer 会让网关把请求判成跨站访问并返回 HTTP 403（部署机日志可见
    登录探针成功后，首个营销列表请求即失败）。

    这里只标记本采集器已抓包确认的三个营销端点，通过 ``api_post`` 的
    ``headers`` 参数交给 ``PddClient.request`` 在 anti 默认头之后合并，
    从而保留 anti-content 与生成器配套 UA，仅纠正请求来源。
    """

    if endpoint not in {PROMOTION_LIST_URL, PLAN_INFO_URL, RANGE_REPORT_URL}:
        return None
    return {
        "origin": MARKETING_BASE,
        "referer": PROMOTION_REFERER,
    }


def _is_product_endpoint(endpoint: str) -> bool:
    """判断端点是否为已确认的商品总成交明细接口（允许 query 后缀）。"""

    return str(endpoint).split("?", 1)[0].rstrip("/").endswith(PRODUCT_DETAIL_ROUTE)


def _product_headers(endpoint: str) -> Optional[Dict[str, str]]:
    """商品接口在 mms 域，只补同源 Origin；Referer/其余特征由浏览器捕获。"""

    if not _is_product_endpoint(endpoint):
        return None
    return {"origin": PRODUCT_ORIGIN}


def _scalar(value: Any) -> Any:
    """拆出拼多多常见的 ``{unit, value, unitCode}`` 指标值。"""

    if isinstance(value, Mapping) and "value" in value and set(value).issubset({"value", "unit", "unitCode"}):
        return value.get("value")
    return value


def _metrics(value: Any) -> Dict[str, Any]:
    """把 reportInfo/sumReport 的嵌套指标对象展开成扁平字典。"""

    if not isinstance(value, Mapping):
        return {}
    return {str(key): _scalar(item) for key, item in value.items()}


def _rows(body: Any) -> List[Mapping[str, Any]]:
    """从常见分页/嵌套响应中取出对象行列表。"""

    if isinstance(body, list):
        return [item for item in body if isinstance(item, Mapping)]
    if not isinstance(body, Mapping):
        return []
    for key in ("adInfos", "records", "list", "rows", "items", "data", "result"):
        if key not in body:
            continue
        value = body[key]
        if isinstance(value, list):
            return [item for item in value if isinstance(item, Mapping)]
        if isinstance(value, Mapping):
            found = _rows(value)
            if found:
                return found
    return []


def _ensure_complete_pagination(
    *,
    label: str,
    total_field: str,
    total: int,
    fetched: int,
    pages: int,
    page_size: int,
) -> None:
    """校验分页结果的条数和页数都完整，缺失或偏少时拒绝入库。

    为什么同时校验两个维度：只判断「本页不满一页就停止」会把提前出现的短页
    当成已到末页；只核对条数又无法发现一次响应异常超量返回、实际少请求了
    应有页数。这里约定 ``total=0`` 对应 0 个有数据的页（接口仍会返回一个空页
    供确认），正数则应有 ``ceil(total / page_size)`` 个非空页。空页、短页只能
    作为停止信号，最终仍须通过本函数，否则明确抛出异常，不写不完整快照。
    """

    if fetched != total:
        raise RuntimeError(
            f"{label}分页条数与 {total_field} 不一致: fetched={fetched}, "
            f"{total_field}={total}, pages={pages}, page_size={page_size}"
        )
    expected_pages = (total + page_size - 1) // page_size if total else 0
    if pages != expected_pages:
        raise RuntimeError(
            f"{label}分页页数与 {total_field} 不一致: pages={pages}, "
            f"expected_pages={expected_pages}, {total_field}={total}, "
            f"fetched={fetched}, page_size={page_size}"
        )


def _result(body: Any) -> Mapping[str, Any]:
    """取顶层 ``result``；响应本身就是数据对象时原样返回。"""

    if isinstance(body, Mapping):
        nested = body.get("result")
        if isinstance(nested, Mapping):
            return nested
        return body
    return {}


def _post(client: Any, endpoint: str, body: Dict[str, Any], request: Optional[Callable[..., Any]] = None) -> Any:
    """统一发起 POST；优先使用注入的回调，其次复用 PddClient.api_post。"""

    if request is not None:
        return request(endpoint, body)
    if client is None:
        raise RuntimeError("采集器需要注入 client 或 request 回调")
    # 商品报表走专属实时凭证/动态字体适配器，和营销子域使用不同的 Origin、
    # Referer、anti-content 与字体，不能误走 marketing_post。
    if _is_product_endpoint(endpoint):
        product_post = getattr(client, "product_post", None)
        if callable(product_post):
            return product_post(endpoint, json_body=body, headers=_product_headers(endpoint))
        api_post = getattr(client, "api_post", None)
        if callable(api_post):
            try:
                return api_post(endpoint, json_body=body, headers=_product_headers(endpoint))
            except TypeError:
                # 离线替身可能只接受 endpoint/json_body 两个参数。
                return api_post(endpoint, json_body=body)
        raise TypeError("client 未提供 api_post 或 product_post 方法")
    # 真实利润采集传入 BrowserMarketingClient：它从营销页取新鲜凭证，并把
    # anti-content 与 body.crawlerInfo 同步；mock client 没有该方法，继续走原路径。
    marketing_post = getattr(client, "marketing_post", None)
    if callable(marketing_post):
        headers = _marketing_headers(endpoint)
        return marketing_post(endpoint, json_body=body, headers=headers)
    api_post = getattr(client, "api_post", None)
    if callable(api_post):
        headers = _marketing_headers(endpoint)
        try:
            if headers is not None:
                # 真实 PddClient 会先注入 anti 默认头，再合并这里的同源头；
                # 因此不能只依赖 referer= 参数，否则会被 anti 的 mms Referer 覆盖。
                return api_post(
                    endpoint,
                    json_body=body,
                    referer=PROMOTION_REFERER,
                    headers=headers,
                )
            return api_post(endpoint, json_body=body, referer=PROMOTION_REFERER)
        except TypeError:
            # 测试替身可能只接受 (endpoint, json_body=...)；真实 PddClient 支持
            # referer 与 headers，本分支只为兼容离线替身，不影响线上请求头。
            return api_post(endpoint, json_body=body)
    raise TypeError("client 未提供 api_post 方法，请注入 request 回调")


def _list_body(day: str, page: int, page_size: int, scenes_mode: int) -> Dict[str, Any]:
    """构造商品营销列表请求体，字段对齐 2026-12-27 抓包。"""

    return {
        "clientType": 1,
        "blockType": 3,
        "withTagsInfo": True,
        "beginDate": day,
        "endDate": day,
        "pageNumber": page,
        "pageSize": page_size,
        "sortBy": 9999,
        "orderBy": 9999,
        "filter": {},
        "scenesMode": scenes_mode,
        "showGoodsPromotionHistoryReport": False,
    }


def _fetch_promotion_rows(
    client: Any,
    day: str,
    *,
    page_size: int,
    scenes_mode: int,
    endpoint: str = PROMOTION_LIST_URL,
    request: Optional[Callable[..., Any]] = None,
    max_pages: int = 10000,
) -> List[Mapping[str, Any]]:
    """按 ``totalAdNum`` 拉全商品营销列表，校验条数/页数后按场景过滤。

    ``totalAdNum`` 是平台给出的本次筛选总条数；必须存在且为非负整数，否则无法
    证明分页完整，直接拒绝，避免把接口改版或半途空页误当成正常结束。校验使用
    接口原始行数（过滤场景前），因此全店托管请求混入其它场景的行也计入平台总数。
    """

    all_rows: List[Mapping[str, Any]] = []
    page = 1
    fetched = 0
    pages = 0
    while True:
        body = _post(client, endpoint, _list_body(day, page, page_size, scenes_mode), request)
        result = _result(body)
        if result.get("totalAdNum") is None:
            raise RuntimeError("商品营销响应缺少 totalAdNum，无法校验分页完整性")
        try:
            total = int(result["totalAdNum"])
        except (TypeError, ValueError) as exc:
            raise RuntimeError("商品营销响应 totalAdNum 不是有效整数") from exc
        if total < 0:
            raise RuntimeError("商品营销响应 totalAdNum 为负数")
        page_rows = _rows(body)
        fetched += len(page_rows)
        if page_rows:
            pages += 1
        for row in page_rows:
            row_scene = row.get("scenesMode")
            # 真实响应带 scenesMode；请求 scenesMode=3 可能同时返回多种场景，稳妥再过滤。
            if row_scene is not None and str(row_scene) != str(scenes_mode):
                continue
            all_rows.append(row)
        if not page_rows:
            break
        if len(page_rows) < page_size:
            break
        if total is not None and fetched >= total:
            break
        page += 1
        if page > max_pages:
            raise RuntimeError(f"商品营销分页超过 {max_pages} 页，疑似接口游标异常")
    _ensure_complete_pagination(
        label="商品营销",
        total_field="totalAdNum",
        total=total,
        fetched=fetched,
        pages=pages,
        page_size=page_size,
    )
    return all_rows


def _normalize_promotion_row(row: Mapping[str, Any], shop_id: str, *, include_raw: bool = True) -> Dict[str, Any]:
    """把一条 adInfo 转换成标准商品推广明细。"""

    goods_info = row.get("goodsInfo") if isinstance(row.get("goodsInfo"), Mapping) else {}
    group_info = row.get("adGroupInfo") if isinstance(row.get("adGroupInfo"), Mapping) else {}
    report_info = row.get("reportInfo") if isinstance(row.get("reportInfo"), Mapping) else {}
    metrics = _metrics(report_info)
    goods_id = row.get("goodsId") or goods_info.get("goodsId")
    status_code = row.get("adStatus")
    # adStatusForMms 是页面展示所用的状态码；真实在线样本中 adStatus=7 表示
    # 「到达日限额」，而旧抓包审核驳回为 adStatus=25 / adStatusForMms=6。
    display_status_code = row.get("adStatusForMms")
    if display_status_code is None:
        display_status_code = status_code
    status_label = STATUS_LABELS.get(
        display_status_code, row.get("adStatusLabel") or str(display_status_code or "")
    )
    data: Dict[str, Any] = {
        "shop_id": shop_id,
        "goods_id": str(goods_id) if goods_id is not None else "",
        "ad_id": str(row.get("adId")) if row.get("adId") is not None else "",
        "plan_id": str(row.get("planId")) if row.get("planId") is not None else "",
        "goods_name": str(goods_info.get("goodsName") or row.get("adName") or ""),
        "ad_group_id": str(group_info.get("groupId")) if group_info.get("groupId") is not None else "",
        "ad_group_name": str(group_info.get("groupName") or ""),
        "promotion_status": status_label,
        "promotion_status_code": status_code,
        "daily_budget": _scalar(row.get("maxCost")),
        "target_roi": _scalar(row.get("targetRoi")),
        "spend": metrics.get("spend"),
        "net_gmv": metrics.get("netGmv"),
        "actual_roi": metrics.get("orderSpendNetRoi"),
        "net_orders": metrics.get("netOrderNum"),
        "metrics": metrics,
    }
    if include_raw:
        data["raw"] = dict(row)
    return data


class ProfitCollector(ABC):
    """单一数据源采集器。"""

    @abstractmethod
    def collect(self, task: CollectionTask) -> List[ProfitRecord]:
        """按任务范围返回标准记录。"""
        raise NotImplementedError


class StableCostCollector(ProfitCollector):
    """稳定成本推广商品明细采集器（scenesMode=1）。"""

    def __init__(
        self,
        client: Any | None = None,
        *,
        endpoint: str = PROMOTION_LIST_URL,
        # 营销列表真实接口限制单次最多 50 条；超过时业务返回 errorCode=1。
        page_size: int = 50,
        request: Callable[..., Any] | None = None,
        scenes_mode: int = 1,
        include_raw: bool = True,
    ) -> None:
        self.client = client
        self.endpoint = endpoint
        self.page_size = max(1, min(int(page_size), 50))
        self._request = request
        self.scenes_mode = int(scenes_mode)
        self.include_raw = include_raw

    def collect(self, task: CollectionTask) -> List[ProfitRecord]:
        if task.dry_run:
            return []
        rows = _fetch_promotion_rows(
            self.client,
            task.business_date.isoformat(),
            page_size=self.page_size,
            scenes_mode=self.scenes_mode,
            endpoint=self.endpoint,
            request=self._request,
        )
        records: List[ProfitRecord] = []
        for row in rows:
            data = _normalize_promotion_row(row, task.shop_id, include_raw=self.include_raw)
            if not data["goods_id"]:
                # 无商品 ID 的行无法定位业务对象，丢弃并在后续校验前不让其进入批次。
                continue
            records.append(
                ProfitRecord(
                    data_type="stable_cost_detail",
                    scope_key=task.shop_id,
                    business_key={"shop_id": task.shop_id, "goods_id": data["goods_id"]},
                    business_date=task.business_date,
                    data=data,
                    schema_version=1,
                )
            )
        return records


class WholeShopCollector(ProfitCollector):
    """全店托管：汇总 + 商品明细（scenesMode=3）。"""

    def __init__(
        self,
        client: Any | None = None,
        *,
        list_endpoint: str = PROMOTION_LIST_URL,
        plan_endpoint: str = PLAN_INFO_URL,
        report_endpoint: str = RANGE_REPORT_URL,
        page_size: int = 50,
        request: Callable[..., Any] | None = None,
        include_raw: bool = True,
        end_day_hour: Optional[int] = None,
    ) -> None:
        self.client = client
        self.list_endpoint = list_endpoint
        self.plan_endpoint = plan_endpoint
        self.report_endpoint = report_endpoint
        # 与稳定成本一致，列表接口单页硬上限为 50；即使调用方传入更大值也截断。
        self.page_size = max(1, min(int(page_size), 50))
        self._request = request
        self.include_raw = include_raw
        if end_day_hour is not None:
            normalized_hour = int(end_day_hour)
            if not 0 <= normalized_hour <= 23:
                raise ValueError("end_day_hour 必须在 0..23 之间")
            self.end_day_hour: Optional[int] = normalized_hour
        else:
            self.end_day_hour = None

    def collect(
        self,
        task: CollectionTask,
        *,
        data_types: Iterable[str] | None = None,
    ) -> List[ProfitRecord]:
        """采集全店托管记录，并允许只取汇总或只取商品明细。

        ``data_types`` 是编排层的单类型下推参数：每日单元会拆成汇总和明细两个
        独立任务。明细单元只拉商品分页，跳过计划信息与区间报表；汇总单元已经
        从配置/任务拿到 ``mall_id`` 时直接拉计划和报表，不再为了推导 mallId
        浪费一整轮全量商品分页（每次平台请求还有 10–20 秒节流等待）。
        """

        if task.dry_run:
            return []
        selected = (
            set(data_types)
            if data_types is not None
            else {"whole_shop_summary", "whole_shop_detail"}
        )
        allowed_types = {"whole_shop_summary", "whole_shop_detail"}
        if not selected or not selected.issubset(allowed_types):
            raise ValueError(f"全店托管采集器不支持的数据类型: {sorted(selected - allowed_types)}")
        want_summary = "whole_shop_summary" in selected
        want_detail = "whole_shop_detail" in selected
        day = task.business_date.isoformat()
        # 只有需要商品明细，或需要汇总但任务未提供 mall_id（只能从列表行推导）
        # 时才请求商品列表分页。
        rows: List[Mapping[str, Any]] = []
        if want_detail or (want_summary and not task.mall_id):
            rows = _fetch_promotion_rows(
                self.client,
                day,
                page_size=self.page_size,
                scenes_mode=3,
                endpoint=self.list_endpoint,
                request=self._request,
            )
        records: List[ProfitRecord] = []
        if want_detail:
            for row in rows:
                data = _normalize_promotion_row(row, task.shop_id, include_raw=self.include_raw)
                if not data["goods_id"]:
                    continue
                records.append(
                    ProfitRecord(
                        data_type="whole_shop_detail",
                        scope_key=task.shop_id,
                        business_key={"shop_id": task.shop_id, "goods_id": data["goods_id"]},
                        business_date=task.business_date,
                        data=data,
                    )
                )
        if not want_summary:
            return records

        mall_id = str(task.mall_id or "").strip()
        if not mall_id:
            # 列表第一行可能因过滤或空行缺 mallId；按行找到第一个非空值更稳妥。
            mall_id = next(
                (
                    str(row.get("mallId"))
                    for row in rows
                    if row.get("mallId") not in (None, "")
                ),
                "",
            )
        plan_body = {
            "withPlanInfo": True,
            "withExcellentCaseList": True,
            "withExcludeRefundSuggest": True,
            "withExcludeRefundGuideBidInfo": True,
            "withAssistAdvancedInfo": True,
            "withAdviceInfo": True,
        }
        plan_result = _result(_post(self.client, self.plan_endpoint, plan_body, self._request))
        plan_info = plan_result.get("planInfo") if isinstance(plan_result, Mapping) else {}
        plan_info = plan_info if isinstance(plan_info, Mapping) else {}
        if mall_id:
            entity_id: Any = int(mall_id) if str(mall_id).isdigit() else mall_id
            if self.end_day_hour is not None:
                end_hour = self.end_day_hour
            else:
                beijing_now = datetime.now(_BEIJING_TZ)
                if task.business_date == beijing_now.date():
                    end_hour = beijing_now.hour
                else:
                    # 页面真实抓包中昨日请求的 endDayHour=8 返回 0..8 点共 9 项；
                    # 历史日要全天数据应取合法最大值 23。此前传 24 超出接口范围，
                    # 平台直接返回 HTTP 500，导致每天早间采集昨日汇总时整类失败。
                    end_hour = 23
            report_body = {
                "clientType": 1,
                "entityId": entity_id,
                "queryDimensionType": 0,
                "endDayHour": end_hour,
                "endDate": day,
                "startDate": day,
                "reportPromotionType": 9,
                "scenesModes": [3],
                "blockTypes": [10],
                "withSmartOperatorLogs": True,
                "returnAnchorPoints": True,
                "showGoodsPromotionHistoryReport": False,
                "returnLastUpdateTime": True,
            }
            report_result = _result(_post(self.client, self.report_endpoint, report_body, self._request))
            sum_report = report_result.get("sumReport") if isinstance(report_result, Mapping) else {}
            metrics = _metrics(sum_report)
        else:
            metrics = {}

        summary_data: Dict[str, Any] = {
            "shop_id": task.shop_id,
            "mall_id": mall_id,
            "plan_id": str(plan_info.get("planId")) if plan_info.get("planId") is not None else "",
            "daily_budget": _scalar(plan_info.get("originMaxCost")),
            "target_roi": _scalar(plan_info.get("planTargetRoi")),
            "spend": metrics.get("spend"),
            "net_gmv": metrics.get("netGmv"),
            "actual_roi": metrics.get("orderSpendNetRoi"),
            "net_orders": metrics.get("netOrderNum"),
            "metrics": metrics,
        }
        if self.include_raw:
            summary_data["raw_plan"] = dict(plan_info)
        records.append(
            ProfitRecord(
                data_type="whole_shop_summary",
                scope_key=task.shop_id,
                business_key={"shop_id": task.shop_id, "plan_id": summary_data["plan_id"] or "whole_shop"},
                business_date=task.business_date,
                data=summary_data,
            )
        )
        return records


class ProductCollector(ProfitCollector):
    """商品总成交明细采集器（商品效果页真实接口 + 动态字体解码）。

    请求体/分页字段对齐 2026-12-27 真实页面抓包；接口返回的 ``goodsUv`` 就是
    页面「商品访客数」，按需求字段名映射为 ``new_goods_visitors``；``goodsVcr``
    是页面「成交转化率（成交买家数/商品访客数）」，映射为 ``conversion_rate``。
    ``goodsPv`` 等其它指标、对比值以及原始伪数字字符串全部保留在 ``raw``，
    ``decoded_fields`` 则提供原始行中所有被动态字体混淆字符串的解码结果。
    """

    def __init__(
        self,
        client: Any | None = None,
        *,
        endpoint: Optional[str] = None,
        # 商品效果接口单页最多接受 50 条，默认按上限请求以减少翻页次数。
        page_size: int = 50,
        request: Callable[..., Any] | None = None,
        include_raw: bool = True,
        max_pages: int = 10000,
    ) -> None:
        self.client = client
        self.endpoint = endpoint or PRODUCT_DETAIL_URL
        # 防止异常 page_size 超过接口上限或使分页永不结束。
        self.page_size = max(1, min(int(page_size), 50))
        self._request = request
        self.include_raw = include_raw
        self.max_pages = max(1, int(max_pages))

    def collect(self, task: CollectionTask) -> List[ProfitRecord]:
        if task.dry_run:
            return []
        day = task.business_date.isoformat()
        rows = self._fetch_rows(day, task)
        records: List[ProfitRecord] = []
        for data in rows:
            records.append(
                ProfitRecord(
                    data_type="product_summary",
                    scope_key=task.shop_id,
                    business_key={"shop_id": task.shop_id, "goods_id": data["goods_id"]},
                    business_date=task.business_date,
                    data=data,
                    # 真实动态字体字段进入 v2；v1 保留旧宽泛结构供历史快照读取。
                    schema_version=2,
                )
            )
        return records

    def _fetch_rows(self, day: str, task: CollectionTask) -> List[Dict[str, Any]]:
        """按 totalNum 分页拉全量商品，并在每页返回后立即用当期字体归一化。

        动态字体映射可能逐页变化：适配器每次 ``product_post`` 都会换新凭证
        与字体，而响应返回后才设置当前解码器。如果先把多页原始行攒起来、
        等全部请求结束再统一解码，前面的页面就会被错误地套上最后一页的
        字体映射。因此在请求下一页之前立即归一化本页，锁定当时的解码结果。
        跨页重复的 goods_id 保留首次出现的记录；分页完整性仍按平台原始返回
        行数核对，任何一页响应异常或分页缺失都会让整次 collect 抛错。
        """

        all_rows: List[Dict[str, Any]] = []
        page = 1
        fetched = 0
        pages = 0
        seen_goods: set[str] = set()
        while True:
            # 抓包字段：startDate/endDate 为同一天，queryType=6 对应商品效果页；
            # sortCol/sortType=0/1、actVs=1 均为页面默认排序/视图参数。
            body = {
                "startDate": day,
                "endDate": day,
                "queryType": 6,
                "sortCol": 0,
                "sortType": 1,
                "pageNum": page,
                "pageSize": self.page_size,
                "actVs": 1,
            }
            payload = _post(self.client, self.endpoint, body, self._request)
            result = _result(payload)
            if "goodsDetailList" not in result:
                raise RuntimeError("商品总成交响应缺少 goodsDetailList")
            raw_page_rows = result.get("goodsDetailList")
            if raw_page_rows is None:
                raw_page_rows = []
            if not isinstance(raw_page_rows, list):
                raise RuntimeError("商品总成交响应 goodsDetailList 不是数组")
            page_rows = [item for item in raw_page_rows if isinstance(item, Mapping)]
            if result.get("totalNum") is None:
                raise RuntimeError("商品总成交响应缺少 totalNum，无法校验分页完整性")
            try:
                total = int(result["totalNum"])
            except (TypeError, ValueError) as exc:
                raise RuntimeError("商品总成交响应 totalNum 不是有效整数") from exc
            if total < 0:
                raise RuntimeError("商品总成交响应 totalNum 为负数")
            # fetched 统计平台原始返回行（含重复），用于核对 totalNum 与页数；
            # 去重只影响最终返回的记录，不改变平台分页完整性的判断口径。
            fetched += len(page_rows)
            if page_rows:
                pages += 1
            for row in page_rows:
                goods_id = row.get("goodsId") or row.get("goods_id")
                if goods_id in (None, ""):
                    raise ValueError("商品明细行缺少 goodsId，无法生成稳定业务键")
                goods_key = str(goods_id)
                if goods_key in seen_goods:
                    # 翻页期间排序变化可能让边界商品重复出现；保留首次出现的
                    # 那条记录，继续收集后续页，其他不重复的商品全部保留。
                    continue
                seen_goods.add(goods_key)
                # 关键顺序：response→当前页字体/decoder→立即归一化本页，之后才
                # 发下一页请求。不要移动到分页循环之外。
                all_rows.append(self._normalize_row(row, task))
            if not page_rows:
                break
            if total is not None and fetched >= total:
                break
            if len(page_rows) < self.page_size:
                break
            page += 1
            if page > self.max_pages:
                raise RuntimeError(f"商品总成交分页超过 {self.max_pages} 页，疑似接口分页异常")
        _ensure_complete_pagination(
            label="商品总成交",
            total_field="totalNum",
            total=total,
            fetched=fetched,
            pages=pages,
            page_size=self.page_size,
        )
        return all_rows

    def _decode(self, value: Any, *, strict: bool) -> Any:
        """调用适配器动态字体解码；离线替身没有该方法时保持明文兼容。"""

        if not isinstance(value, str):
            return value
        decoder = getattr(self.client, "decode_product_text", None)
        if callable(decoder):
            return decoder(value, strict=strict)
        if strict and _PRIVATE_USE_PATTERN.search(value):
            raise ValueError("商品字段包含未解码的动态字体字符")
        return value

    def _decoded_fields(self, row: Mapping[str, Any]) -> Dict[str, str]:
        """递归收集原始行中被动态字体改变的全部字符串，保留字段路径。"""

        decoded: Dict[str, str] = {}

        def walk(value: Any, path: str) -> None:
            if isinstance(value, Mapping):
                for key, item in value.items():
                    child = f"{path}.{key}" if path else str(key)
                    walk(item, child)
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    walk(item, f"{path}[{index}]")
            elif isinstance(value, str):
                plain = self._decode(value, strict=False)
                if isinstance(plain, str) and plain != value:
                    decoded[path] = plain

        walk(row, "")
        return decoded

    def _normalize_row(self, row: Mapping[str, Any], task: CollectionTask) -> Dict[str, Any]:
        """把一条商品效果行归一化为下游可读字段，并严格校验必填指标。"""

        missing = [name for name in _PRODUCT_REQUIRED_FIELDS if row.get(name) in (None, "")]
        if missing:
            raise ValueError(f"商品总成交行缺少字段: {missing}")
        goods_id = str(row.get("goodsId") or row.get("goods_id") or "").strip()
        if not goods_id:
            raise ValueError("商品总成交行的 goodsId 为空")
        visitors_raw = self._decode(row.get("goodsUv"), strict=True)
        rate_raw = self._decode(row.get("goodsVcr"), strict=True)
        visitors = str(visitors_raw).strip()
        rate = str(rate_raw).strip()
        if not _PRODUCT_COUNT_PATTERN.fullmatch(visitors):
            raise ValueError(f"商品访客数解码后不是非负整数: {visitors!r}")
        if not _PRODUCT_RATE_PATTERN.fullmatch(rate):
            raise ValueError(f"成交转化率解码后不是有效百分比/数值: {rate!r}")
        stat_date = str(row.get("statDate") or task.business_date.isoformat())
        goods_name = self._decode(row.get("goodsName") or "", strict=False)
        data: Dict[str, Any] = {
            "shop_id": task.shop_id,
            "goods_id": goods_id,
            "goods_name": str(goods_name),
            "stat_date": stat_date,
            # 平台返回原始字符串；按需求名称映射并保留百分比格式，避免浮点误差。
            "new_goods_visitors": visitors,
            "conversion_rate": rate,
        }
        if row.get("goodsPv") not in (None, ""):
            goods_pv = self._decode(row.get("goodsPv"), strict=False)
            data["goods_pv"] = str(goods_pv)
        data["decoded_fields"] = self._decoded_fields(row)
        if self.include_raw:
            data["raw"] = dict(row)
        return data
