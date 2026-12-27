# -*- coding: utf-8 -*-
"""边界 BI「商品总览」官方异步导出协议。

流程与网页一致：
1. POST /v2/goods/overViewPageList 只取 total，确认统计口径与预期条数。
2. 先记录 /asyncExport/list 中已有的任务 id，再 POST /v2/goods/asyncDownload/overViewList。
   创建接口不返回任务 id，所以必须用“新增 id + 模块100 + 文件名含业务日”认领。
3. 轮询列表直到 status=1；status=2 表示平台生成失败。
4. 用任务 id 与 filePath 换一次性下载地址，再取二进制 XLSX。

安全取舍：下载地址可能是带签名的临时 URL，不写入日志、异常文本或数据库。
网络请求不在数据库事务内执行；全部成功并核对条数后才交给落库层。
"""

# datetime：生成导出列表查询的次日日期；业务日期本身由任务传入。
from datetime import date, timedelta
# time：单调时钟用于轮询超时，不受系统时间校准影响；sleep 便于测试注入。
import time
# typing：声明协作客户端类型。
from typing import Any

# requests：仅用于下载临时签名 URL；业务接口仍复用已有 BianjieClient 的 Cookie 与 access-referer。
import requests

from .constants import SHOP_LIST

LIST_EXPORT_PATH = "/asyncExport/list"
CREATE_EXPORT_PATH = "/v2/goods/asyncDownload/overViewList"
OVERVIEW_PATH = "/v2/goods/overViewPageList"
DOWNLOAD_URL_PATH = "/asyncExport/getDownloadUrlByFilePath"
GOODS_MODULE = "100"


class BianjieExportError(RuntimeError):
    """官方导出业务失败（接口拒绝、生成失败或响应结构不符）。"""


def _response_json(response, action: str) -> dict:
    """校验 HTTP 和业务码；异常只带业务码与平台提示，不带 Cookie/URL。"""

    status = int(getattr(response, "status_code", 0) or 0)
    if status < 200 or status >= 300:
        raise BianjieExportError(f"{action} HTTP {status}")
    try:
        body = response.json()
    except ValueError as exc:
        raise BianjieExportError(f"{action} 返回非JSON响应") from exc
    if not isinstance(body, dict):
        raise BianjieExportError(f"{action} 返回结构异常")
    try:
        code = int(body.get("code"))
    except (TypeError, ValueError) as exc:
        raise BianjieExportError(f"{action} 缺少有效业务码") from exc
    if code != 0 or body.get("success") is False:
        message = str(body.get("content") or body.get("message") or "")[:200]
        raise BianjieExportError(f"{action} 失败: code={code} {message}".rstrip())
    return body


def build_goods_overview_payload(business_date: str, shops=SHOP_LIST) -> dict:
    """构造与抓包一致的商品总览单日全量筛选条件。"""

    return {
        "daysType": 1,
        "endDate": business_date,
        "startDate": business_date,
        "shopId": "",
        "exportMode": 0,
        "moreDateExportFlag": False,
        "isSku": False,
        "filterCondition": [],
        "orderCondition": [{"name": "gmv", "sort": "1"}],
        "shopList": [dict(item) for item in shops],
        "pageNum": 1,
        "pageSize": 25,
    }


def fetch_goods_overview_total(client: Any, business_date: str) -> int:
    """查询列表接口的 data.total，作为导出 totalCount 与解析后的核对基准。"""

    response = client.post(OVERVIEW_PATH, json=build_goods_overview_payload(business_date))
    body = _response_json(response, "查询商品总览")
    data = body.get("data")
    if not isinstance(data, dict) or data.get("total") is None:
        raise BianjieExportError("查询商品总览响应缺少 data.total")
    try:
        total = int(data["total"])
    except (TypeError, ValueError) as exc:
        raise BianjieExportError("查询商品总览 data.total 不是整数") from exc
    if total < 0:
        raise BianjieExportError("查询商品总览 data.total 为负数")
    return total


def build_export_create_payload(business_date: str, total_count: int, shops=SHOP_LIST) -> dict:
    """构造网页“导出设置 → 导出表格数据(含明细) → 确定”的提交体。

    与抓包相比保留原有排序、导出模式等字段；exportMode=1、totalCount 及
    不带 pageNum/pageSize 是官方导出与普通分页列表的区别。
    """

    payload = build_goods_overview_payload(business_date, shops=shops)
    payload.pop("pageNum", None)
    payload.pop("pageSize", None)
    payload["exportMode"] = 1
    payload["totalCount"] = int(total_count)
    return payload


def list_export_tasks(client: Any, business_date: str, *, page_size: int = 100) -> list[dict]:
    """读取商品总览模块在业务日前后一天创建的下载中心任务。"""

    day = date.fromisoformat(business_date)
    end = (day + timedelta(days=1)).isoformat()
    tasks: list[dict] = []
    page = 1
    while page <= 100:
        response = client.post(
            LIST_EXPORT_PATH,
            json={
                "module": GOODS_MODULE,
                "keyword": "",
                "status": "",
                "startDate": business_date,
                "endDate": end,
                "pageNow": page,
                "pageSize": int(page_size),
            },
        )
        body = _response_json(response, "查询下载中心")
        data = body.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("list"), list):
            raise BianjieExportError("查询下载中心响应缺少 data.list")
        chunk = [row for row in data["list"] if isinstance(row, dict)]
        tasks.extend(chunk)
        try:
            total = int(data.get("total") or 0)
        except (TypeError, ValueError) as exc:
            raise BianjieExportError("查询下载中心 data.total 不是整数") from exc
        if not chunk or len(tasks) >= total:
            break
        page += 1
    return tasks


def _is_target_task(task: dict, business_date: str, previous_ids: set[str]) -> bool:
    task_id = str(task.get("id") or "").strip()
    filename = str(task.get("fileName") or "")
    return (
        bool(task_id)
        and task_id not in previous_ids
        and str(task.get("module") or "") == GOODS_MODULE
        and filename.startswith("商品总览_")
        and filename.endswith(f"_{business_date}.xlsx")
    )


def create_goods_overview_export(
    client: Any,
    business_date: str,
    total_count: int,
    *,
    previous_ids: set[str],
    shops=SHOP_LIST,
) -> None:
    """提交官方导出；创建响应 data=null 属正常，任务通过随后轮询认领。"""

    response = client.post(
        CREATE_EXPORT_PATH,
        json=build_export_create_payload(business_date, total_count, shops=shops),
    )
    _response_json(response, "创建商品总览导出")


def wait_for_export_ready(
    client: Any,
    business_date: str,
    *,
    previous_ids: set[str],
    timeout_seconds: float = 900,
    poll_interval_seconds: float = 5,
    clock=time.monotonic,
    sleep=time.sleep,
) -> dict:
    """轮询并返回本次新建且生成成功的任务；超时或平台失败都抛异常。"""

    deadline = clock() + max(0.001, float(timeout_seconds))
    interval = max(0.001, float(poll_interval_seconds))
    while True:
        candidates = [
            task
            for task in list_export_tasks(client, business_date)
            if _is_target_task(task, business_date, previous_ids)
        ]
        ready = [task for task in candidates if str(task.get("status")) == "1"]
        if ready:
            # 只创建了一个任务；若列表存在重复投影，优先取生成时间最新的成功任务。
            ready.sort(key=lambda task: (str(task.get("gmtCreate") or ""), str(task.get("id") or "")))
            selected = ready[-1]
            if not str(selected.get("filePath") or "").strip():
                raise BianjieExportError("导出任务成功但缺少 filePath")
            return selected
        failed = [task for task in candidates if str(task.get("status")) == "2"]
        if failed:
            raise BianjieExportError(f"官方导出生成失败: task_id={failed[-1].get('id')}")
        if clock() >= deadline:
            raise TimeoutError(f"等待官方导出超时: {business_date}")
        sleep(interval)


def download_export_xlsx(client: Any, task: dict, *, timeout_seconds: float = 120) -> bytes:
    """换取临时地址并下载 XLSX 二进制；签名地址不落日志。"""

    task_id = str(task.get("id") or "").strip()
    file_path = str(task.get("filePath") or "").strip()
    response = client.get(
        DOWNLOAD_URL_PATH,
        params={"id": task_id, "filePath": file_path},
    )
    body = _response_json(response, "换取导出文件下载地址")
    url = body.get("data")
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        raise BianjieExportError("下载地址响应结构异常")
    download = requests.get(url, timeout=float(timeout_seconds))
    status = int(getattr(download, "status_code", 0) or 0)
    if status < 200 or status >= 300:
        raise BianjieExportError(f"下载官方导出文件 HTTP {status}")
    content = download.content
    # XLSX 是 ZIP 容器，以 PK 开头；先拦截错误页/空响应，再由解析器严格校验。
    if not isinstance(content, (bytes, bytearray)) or len(content) < 4 or bytes(content[:2]) != b"PK":
        raise BianjieExportError("下载内容不是有效的 XLSX 文件")
    return bytes(content)
