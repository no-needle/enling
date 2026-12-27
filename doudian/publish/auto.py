# -*- coding: utf-8 -*-
"""无影刀抖店上架主循环（对照 process70 + process69 + process33）。

编排（队列 loop，浏览器跨任务复用）
--------------------------------
1. 打开日常 Chrome → 进抖店首页
2. 读 MySQL ``上架规格信息表``（可选随机编号去重；对齐 process70 循环前）
3. 循环：
   a. 恩零取任务
   b. 用 ``record_id`` 查飞书 → 完整上架参数
   c. 复用已开页面，核对顶栏店名。店铺不符时退出并重新登录，再核对店名。
   d. 下素材 → 创建页采签 → ``publish_product`` 接口上架
   e. 本机暂存送审回执。首查详情可见或下游确认审核通过后，才向飞书和 MySQL 写入正式商品信息。
   f. 明确通道拒绝后按店记住网页提交方式，未解决的风控仍暂停等人工核对。
      单间再等 45–75 秒，下一单上传前随机逛 ``/ffa/g/list`` 或刚上架详情
   g. 单笔异常只记日志/ack「数据异常」，**不退出循环**
   h. 队列空：默认**不退出**，保持浏览器登录，按 ``wait_seconds`` 继续轮询
4. 仅 ``max_tasks`` 达上限、或 ``exit_when_empty=True``、或进程被中断时关浏览器

once 模式仍可单独 ``open/close`` 一扇窗；也可注入已有 ``browser``。

说明：新版 Chrome 对默认 User Data 禁用 CDP 9222，上架不再 ``connect_over_cdp``。
"""

from __future__ import annotations

# ContextVar 隔离并发任务的调度方式。仅支持审核下游的网关可以让本次上架提前交接。
from contextvars import ContextVar

# contextmanager 将数据库连接与记录锁绑定在同一个作用域，异常退出时也释放锁。
from contextlib import contextmanager

# hashlib：对飞书表、记录和店铺组合取摘要，避免把凭据或外部输入直接用于本机文件名。
import hashlib

# json：报告打印。
import json

# os：读渠道/店铺/消费者。
import os

# time：上架时间戳。
import time

# traceback：失败备注。
import traceback

# Path：素材目录。
from pathlib import Path

# typing：报告。
from typing import Any

# urlsplit：按域名和路径识别店铺接口，查询串中的签名和凭据不参与匹配。
from urllib.parse import urlsplit

# requests：飞书客户端遇到 HTTP 错误或连接中断时会抛出 RequestException。
from requests.exceptions import RequestException

from common.defaults import resolve_cdp_url
from common.db import DbError, MysqlClient
from common.envload import repo_root
from common.feishu import FeishuApiError
from common.runlog import get_logger
from common.taskhub import TaskHubClient, TaskHubError
from common.taskhub.lease import LeaseKeeper, LeaseLost, renew_interval_seconds

from ..browser.auth import ensure_login as doudian_ensure_login
from ..browser.auth import logout as doudian_logout
from ..browser.auth import switch_shop as doudian_switch_shop
from ..browser.login import BrowserLoginError, resolve_home_url
from ..browser.runtime import DoudianPublishBrowser
from ..browser.shop_switch import (
    read_current_shop_name,
    resolve_shop_name,
)
from .feishu.assets import AssetError, prepare_product_assets
from .feishu.load import (
    DoudianFeishuLoader,
    FeishuLoadError,
    build_task_params_from_queue_task,
    get_text,
)
from .product import ProductApiError, ProductPublisher
from .feishu.product import (
    DEFAULT_FOLDERS, build_skus_from_product, list_images, list_unsupported_images,
    load_freight_config, normalize_asset_name, validate_main_image_aspects,
)
from .feishu.spec_db import (
    collect_spec_rows_from_product,
    load_spec_code_map,
    write_one_published_to_db,
)
from .anti_risk import (
    AntiRiskConfig,
    apply_risk_flags,
    browse_before_next_product,
    load_anti_risk_config,
    sleep_publish_interval,
    wait_for_human_risk_unblock,
)
from ..client import DoudianClient
from .sign import query_params_without_sign
from .pipeline import attach_product_identity, build_product_link, dump_report, publish_product
from .risk import (
    BrowserRiskError,
    DoudianBrowserRiskSession,
    make_execute_js,
)

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from common.browser.rpa import rpa_action


class AutoPublishError(Exception):
    """自动上架编排失败。"""


def _verify_publish_shop(
    browser: DoudianPublishBrowser, target: str, *, login: bool, login_phone: str | None = None
) -> None:
    """登录后先选店，再用商家后台响应或顶栏确认上架目标。"""
    if not target:
        raise AutoPublishError("未提供上架目标店铺，已停止上架")

    log = get_logger("doudian.publish.auto")
    # 登录跳转可能关闭原标签。跨标签保留登录进度，限制恢复次数且不重放商品提交。
    progress = {"sms": False, "logout": False}
    for attempt in range(2):
        page = browser.page
        try:
            _check_shop_page(browser, target, login=login, login_phone=login_phone,
                             recovering=bool(attempt), progress=progress)
            return
        except Exception as exc:
            if not page.is_closed() and "Target page, context or browser has been closed" not in str(exc):
                raise
            if attempt:
                raise AutoPublishError("抖店页面再次关闭，未能核验店铺，已停止上架") from exc
            log.warning("步骤:抖店页面关闭，在原浏览器中重新选择标签并核验登录态")
            try:
                browser._page = browser._select_cdp_page()
            except Exception as reconnect_error:
                raise AutoPublishError("抖店浏览器连接已断开，无法恢复标签页，请检查自动化 Chrome") from reconnect_error


def _check_shop_page(
    browser: DoudianPublishBrowser, target: str, *, login: bool, login_phone: str | None,
    recovering: bool, progress: dict[str, bool],
) -> None:
    """每个标签独立监听店铺响应，切店和重新登录时丢弃上一轮请求。"""
    page = browser.page
    response_shop = ""
    shop_requests = set()

    def remember_shop_request(request: Any) -> None:
        url = urlsplit(request.url)
        # 在登录流程返回之前标签也可能关闭，只记录发码动作，不保存手机号或请求内容。
        if (url.hostname in {"fxg-sso.jinritemai.com", "fxg.jinritemai.com"}
                and request.method == "POST" and "sms" in url.path.lower() and "send" in url.path.lower()):
            progress["sms"] = True
        if url.hostname == "fxg.jinritemai.com" and url.path == "/center/qualification/shop/info":
            shop_requests.add(request)

    def capture_shop_response(response: Any) -> None:
        nonlocal response_shop
        if response.request not in shop_requests:
            return
        shop_requests.discard(response.request)
        if not response.ok:
            return
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            # 响应体读取失败时，由现有页面店名校验兜底。
            return
        if not isinstance(body, dict) or body.get("code") != 0:
            return
        data = body.get("data")
        name = data.get("shop_name") if isinstance(data, dict) else None
        if isinstance(name, str) and name.strip():
            response_shop = name.strip()

    def clean_name(value: str) -> str:
        # 仅清理排版字符，保留店名内部的词间隔，防止相似店铺被合并。
        return " ".join(value.replace("\u200b", "").replace("\ufeff", "").split())

    target = clean_name(target)
    if not target:
        raise AutoPublishError("未提供有效的上架目标店铺，已停止上架")

    def confirmed() -> tuple[bool, str]:
        # 页面刷新时可能短暂显示旧店名。接口只认完整店名，顶栏须连续两次匹配。
        previous = ""
        current = ""
        for attempt in range(11):
            if attempt:
                page.wait_for_timeout(300)
            if page.is_closed():
                raise AutoPublishError("抖店页面已关闭，无法核验店铺")
            header = "" if response_shop else read_current_shop_name(page)
            # Playwright 读取顶栏期间也会派发响应事件，取样后再决定数据来源。
            if shop_requests:
                previous = ""
                current = ""
                continue
            if response_shop:
                current = clean_name(response_shop)
                return current == target, current
            current = clean_name(header)
            suffix = current[len(target):].split()
            matches = current == target or (
                current.startswith(target + " ") and bool(suffix) and all(
                    word in {"旗舰店", "专卖店", "专营店", "普通店", "官方旗舰店", "正常营业", "店铺信息"}
                    for word in suffix
                )
            )
            if matches and previous == current:
                return True, current
            previous = current
        # 错误提示使用最后一次判断的快照，禁止重新读取已经发生变化的页面。
        if shop_requests:
            raise AutoPublishError(f"店铺信息接口尚未返回，无法确认上架店铺，任务店铺={target}")
        return False, current

    # 必须在导航或登录前挂钩，浏览器自行管理 Cookie 和请求签名。
    page.on("request", remember_shop_request)
    page.on("response", capture_shop_response)
    try:
        if not login or recovering:
            rpa_action(page.goto, resolve_home_url(), wait_until="domcontentloaded", timeout=60_000)
            matched, current = confirmed()
            if matched:
                return
            if not login:
                raise AutoPublishError(f"无法确认上架店铺，任务店铺={target}，当前店铺={current or '未识别'}")
            if progress["sms"] and not current:
                raise AutoPublishError("验证码已发送，恢复页面后未确认登录，请先完成登录再重试")

        for attempt in range(2):
            shop_requests.clear()
            response_shop = ""
            # 旧标签已发码时仅继续切店，避免重复进入短信登录流程。
            if not (recovering and progress["sms"] and not attempt):
                summary = doudian_ensure_login(
                    browser, shop=target, switch_after=False, phone=login_phone,
                    navigate=not recovering or bool(attempt),
                )
                if (summary.get("phone_login") or {}).get("attempted"):
                    progress["sms"] = True
            matched, current = confirmed()
            if matched:
                return
            previous = current
            shop_requests.clear()
            response_shop = ""
            try:
                doudian_switch_shop(page, target)
                # 刷新主页确认实际生效的会话，不能仅凭切店按钮点击成功就提交。
                shop_requests.clear()
                response_shop = ""
                rpa_action(page.goto, resolve_home_url(), wait_until="domcontentloaded", timeout=60_000)
                matched, current = confirmed()
                if matched:
                    return
                reason = f"切换后店铺为{current or '未识别'}"
            except BrowserLoginError as exc:
                reason = f"未能完成切店或读取列表（{exc}）"
            # 已进行过短信登录、没有明确的任务手机号或未识别当前店时，不退出未知账号。
            if (attempt or not previous or previous == target or not login_phone
                    or not (len(login_phone) == 11 and login_phone.isdigit())
                    or progress["sms"] or progress["logout"]):
                raise AutoPublishError(f"抖店核验失败，原店铺={previous or '未识别'}，目标={target}，{reason}")
            get_logger("doudian.publish.auto").warning(
                "步骤:旧会话切店失败，退出后按任务手机号重新登录一次，原店铺=%s 目标=%s", previous, target
            )
            shop_requests.clear()
            response_shop = ""
            rpa_action(page.goto, resolve_home_url(), wait_until="domcontentloaded", timeout=60_000)
            matched, current = confirmed()
            if matched:
                return
            if not current:
                raise AutoPublishError("刷新后无法识别当前店铺，已停止自动退出和上架")
            progress["logout"] = True
            doudian_logout(page)
    finally:
        page.remove_listener("response", capture_shop_response)
        page.remove_listener("request", remember_shop_request)



def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or "").strip()


def _spec_binding_error(product: dict[str, Any], root: Path) -> str:
    """有规格图时要求每个在售规格独立匹配，避免把「只」和「支」等差异猜成同一款。"""
    folder = root / (product.get("folders") or {}).get("spec", DEFAULT_FOLDERS["spec"])
    supported = list_images(folder)
    files = supported + list_unsupported_images(folder)
    direct = product.get("skus") or []
    if not files and not any(s.get("_spec_path") or s.get("spec_pic") for s in direct):
        return ""
    # 复用发布流程的同名和规范化匹配，跳过模板中不参与上架的规格。
    skus = direct or build_skus_from_product(product, folder)
    # 同名优先；规范化后若存在多张候选，不能默认采用目录中排在第一张的图。
    candidates: dict[str, list[Path]] = {}
    for file in supported:
        candidates.setdefault(normalize_asset_name(file.stem), []).append(file)
    used = {}
    missing = []
    for sku in skus:
        name = str(sku["name"])
        path = sku.get("_spec_path") or (folder / sku["spec_pic"] if sku.get("spec_pic") else None)
        if not path or not Path(path).is_file():
            missing.append(name)
            continue
        if not direct:
            matches = candidates.get(normalize_asset_name(name), [])
            exact = [file for file in matches if file.stem == name]
            choices = exact or matches
            if len(choices) > 1:
                return f"规格图匹配到多个文件：{name} → " + "、".join(file.name for file in choices)
            if choices and choices[0].resolve() != Path(path).resolve():
                return f"规格图匹配结果不一致：{name}，请核对图片文件名"
        image = Path(path).resolve()
        if image in used:
            return f"规格图重复绑定：{used[image]}、{name} 同时匹配 {image.name}，请逐一核对"
        used[image] = name
    if missing:
        return ("规格图匹配失败，请将图片文件名改为对应规格名。未匹配规格："
                + "、".join(missing) + "；实际文件：" + ("、".join(p.name for p in files) or "无"))
    return ""


def _stock_delivery_days(product: dict[str, Any]) -> str:
    """抖店现货以天为单位，未指定时按业务要求承诺 48 小时内发货。"""
    for field in ("delivery_delay_day", "发货时效"):
        value = product.get(field)
        if value is not None and str(value).strip():
            return str(value).strip()
    return "2"


def _record_id_of(product: dict[str, Any]) -> str:
    return str(
        product.get("记录id")
        or product.get("record_id")
        or product.get("id")
        or ""
    ).strip()


def _publish_record(page, client, pid: str, status: int) -> dict | None:
    """按发布记录分页查找指定商品，列表缺席不能证明审核失败。"""
    # 按首次返回的总数分页，避免仅查前 100 条导致漏判，也不追逐新增记录。
    index = 0
    total = None
    received = 0
    while True:
        query = dict(page=index, pageSize=20, publish_status=status)
        if page is None:
            # 下游使用同一份已核对店铺的会话，公共参数由客户端自动补齐。
            response = client.get("/product/tproduct/publishList", params=query, timeout=10, allow_redirects=False)
            response.raise_for_status()
            body = response.json()
        else:
            params = query_params_without_sign(client)
            params.update(query)
            body = page.evaluate("""async params => {
                if (location.origin !== "https://fxg.jinritemai.com") return null;
                const response = await fetch("/product/tproduct/publishList?" + new URLSearchParams(params),
                    {signal: AbortSignal.timeout(4000), cache: "no-store"});
                return response.ok ? await response.json() : null;
            }""", params)
        if (not isinstance(body, dict) or not ({"code", "st"} & body.keys())
                or any(str(body[key]) != "0" for key in ("code", "st", "errno") if key in body)):
            raise ValueError("发布记录查询失败")
        rows = body.get("data")
        if not isinstance(rows, list):
            raise ValueError("发布记录格式异常")
        # 缺失商品标识或状态时无法排除目标商品仍在审核。让上层重查，避免误认查询成功。
        for row in rows:
            if not isinstance(row, dict) or not row.get("product_id") or row.get("publish_status") in (None, ""):
                raise ValueError("发布记录字段不完整")
            if str(row["product_id"]) == pid and str(row["publish_status"]) == str(status):
                return row
        received += len(rows)
        if total is None:
            if "total" not in body and len(rows) >= 20:
                raise ValueError("审核列表缺少分页总数")
            total = int(body.get("total", len(rows)))
            if total < 0:
                raise ValueError("审核列表分页总数异常")
        if not rows and index * 20 < total:
            raise ValueError("审核列表分页不完整")
        index += 1
        if index * 20 >= total:
            # 实际返回的记录不足时，目标商品可能恰好在缺失的部分，不能视为审核列表已查完。
            if received < total:
                raise ValueError("审核列表分页不完整")
            return None


def _pending_review(page, client, pid: str) -> bool:
    return _publish_record(page, client, pid, 0) is not None


def _rejection_reason(page, client, pid: str) -> str:
    # 仅凭买家页打不开或状态数字不能认定驳回。还要有该商品的实际审核原因。
    row = _publish_record(page, client, pid, 2)
    reason = (row or {}).get("audit_reason")
    # 空对象、数字占位值转成字符串也会有内容，不能据此释放防重复提交的回执。
    messages = []
    for item in reason if isinstance(reason, list) else [reason]:
        if isinstance(item, dict):
            item = item.get("reason") or item.get("message") or item.get("reject_reason")
        if isinstance(item, str) and item.strip():
            messages.append(item.strip())
    # 下游接口按商品 ID 精确命中驳回列表且已有审核时间时，平台可能未提供文字原因。
    if page is None and row and not messages and int(row.get("audit_time") or 0) > 0:
        return "平台未提供驳回原因，请在抖店后台查看"
    return "、".join(messages)[:400]


def _buyer_detail_state(context, report):
    """每次复查都重新打开详情，避免沿用送审时的失效页。"""
    pid = str(report["商品ID"])
    state = "待核验"
    try:
        page = context.new_page()
        try:
            # 两种页面 HTML 和业务状态码均相同，必须核对动态详情中的原始字符串 ID。
            with page.expect_response(
                "https://haohuo.jinritemai.com/aweme/v2/shop/promotion/pack/h5/**",
                timeout=12000,
            ) as response:
                page.goto(build_product_link(pid), wait_until="commit", timeout=10000)
            body = response.value.json()
            info = (body.get("promotion_h5") or {}).get("basic_info_data") or {}
            fallback = (body.get("fallback_page") or {}).get("status")
            if response.value.ok and body.get("status_code") == 0:
                if fallback == 1 and (not info.get("product_id") or str(info["product_id"]) == pid):
                    state = "商品已失效"
                elif (not fallback and str(info.get("product_id")) == pid
                      and str((info.get("title_info") or {}).get("title") or "").strip()):
                    state = "详情可见"
        finally:
            page.close()
    except LeaseLost:
        raise
    except Exception as exc:
        # 防止异常 URL 中的会话参数进入飞书，网络故障保留待核验状态。
        report.setdefault("warn", []).append(f"详情查询异常：{type(exc).__name__}")
    report["买家页状态"] = state
    return state


_REVIEW_NOTE = "商品已提交，待核验，请勿重复发布"
# 旧备注仍用于识别跨设备重试。独立查询链路对外只展示审核中，不把查询异常当作驳回。
_PENDING_NOTE = "商品已提交，审核中，请勿重复发布"


_defer_review = ContextVar("doudian_defer_review", default=False)


def _review_once(context, report, seller_page, previous, *, review_shop=None):
    """新旧网关复用同一轮核验。返回下次复查的进度，得出终态时返回 None。"""
    from common.taskhub.lease import ensure_lease

    ensure_lease()
    pid = str(report["商品ID"])
    attempt = int(previous.get("attempt", 0)) + 1
    seen = bool(previous.get("seen_pending"))
    missing = int(previous.get("missing", 0))
    errors = 0
    # 同步轮询会复用报告，不能把上一轮的审核中或失效页当成本次查询结果。
    report.pop("商品核验", None)
    report.pop("买家页状态", None)
    review_failed = False
    try:
        if review_shop is not None:
            # 本机登录态可能已经切换。先校验商家身份，避免把其他店铺的空列表当成审核结束。
            client = DoudianClient()
            client.load_session()
            response = client.get("/center/qualification/shop/info", timeout=10, allow_redirects=False)
            response.raise_for_status()
            body = response.json()
            # 实测资质接口可能单独返回参数解析错误。仅此时允许依据原回执和商家列表
            # 中完全相同的商品 ID 核验，空列表不能证明通过，明确店铺不符仍停止。
            name = str((body.get("data") or {}).get("shop_name") or "").strip()
            if str(body.get("code")) == "1000004" and not name:
                report.setdefault("warn", []).append("店铺接口参数异常，改按原商品 ID 核对商家发布记录")
            elif str(body.get("code")) != "0" or name != review_shop:
                raise ValueError("本机抖店登录已失效或店铺不匹配")
        else:
            # 原上架任务首查仍可直接成功。独立审核任务只读商家发布记录，不打开商品链接。
            detail = _buyer_detail_state(context, report)
            if detail == "详情可见":
                attach_product_identity(report, pid)
                report["商品核验"] = "详情可见"
                return None
            if seller_page is None:
                report["商品核验"] = "核验失败"
                report.setdefault("block", []).append(f"{_REVIEW_NOTE}。没有商家页面，无法确认审核状态")
                return None
            client = DoudianClient()
            client.load_session()
        if _pending_review(seller_page, client, pid):
            seen = True
            missing = 0
            report["商品核验"] = "审核中"
            reason = "核验超时，平台仍在审核中"
        else:
            rejection = _rejection_reason(seller_page, client, pid)
            if rejection:
                report["商品核验"] = "审核驳回"
                # 独立任务的目标是查明结果，驳回也表示查询完成。原发布任务仍需阻止成功入库。
                if review_shop is not None:
                    report["审核原因"] = rejection
                else:
                    report["block"].append(f"审核驳回，{rejection}")
                return None
            if review_shop is not None:
                # 离开审核中列表存在同步延迟。仅接受同一商品已审核且无驳回原因的通过记录。
                passed = _publish_record(None, client, pid, 1)
                if passed and int(passed.get("audit_time") or 0) > 0 and not passed.get("audit_reason"):
                    attach_product_identity(report, pid)
                    report["商品核验"] = "审核通过"
                    return None
                missing += 1
                # 发布列表可能延迟同步。连续三轮都找不到记录后，才按原商品 ID 查商家详情。
                # 详情可读不能证明审核通过，只有明确的业务错误才停止复查，保留回执防止重复发布。
                if missing >= 3 and not passed:
                    try:
                        ProductPublisher(client).preview_detail(pid)
                    except ProductApiError as exc:
                        if (str(exc.body.get("code")) != "200"
                                or exc.body.get("msg") != "商品不存在或已彻底删除"):
                            raise
                        report["商品核验"] = "核验失败"
                        report.setdefault("block", []).append(
                            f"{_REVIEW_NOTE}。抖店返回商品不存在或已彻底删除，请在原店铺核对商品 {pid}"
                        )
                        return None
                reason = "发布记录未确认审核结果，请在抖店后台核对原商品"
            elif detail != "商品已失效":
                # 买家页超时、响应不完整或商品不匹配，都不能证明旧商品已经失效。
                errors = int(previous.get("errors", 0)) + 1
                reason = "买家页查询未能确认原商品，请稍后复查"
            else:
                missing += 1
                reason = "审核中及驳回记录均未确认结果，买家页已失效，请在抖店后台核对原商品"
    except LeaseLost:
        raise
    except Exception as exc:
        # 网络中断或分页异常不能作为审核结果，记录连续失败次数，避免无限重排。
        review_failed = True
        errors = int(previous.get("errors", 0)) + 1
        reason = f"审核列表查询失败（{type(exc).__name__}）"
    if errors:
        # 必须连续得到明确的失效页，中途接口异常时重新计数。
        missing = 0
    # 独立任务每轮释放设备。列表暂时为空或查询超时都不能证明终态；
    # seen_pending 只表示平台确实返回过在审记录，不能为统一显示而改写。
    if review_shop is not None or _defer_review.get():
        report["商品核验"] = "审核中"
        if errors or missing:
            report.setdefault("warn", []).append("本轮未取得平台审核结果，将继续查询原商品")
    elif attempt >= 60 or errors >= 3 or missing >= 3:
        if review_failed and seen:
            # 网络中断时保留最后一次确认的审核状态，任务本身仍报告查询失败。
            report["商品核验"] = "审核中"
        elif report.get("商品核验") != "审核中":
            report["商品核验"] = "核验失败"
        report["block"].append(f"{_REVIEW_NOTE}。{reason}")
        return None
    return {"attempt": attempt, "seen_pending": seen, "missing": missing, "errors": errors}


def _verify_product_page(context: Any, report: dict[str, Any], seller_page=None) -> None:
    """旧网关在本任务内等待，新网关只执行首查，后续均核对同一商品的审核记录。"""
    log = get_logger("doudian.publish.auto")
    progress = {}
    while True:
        progress = _review_once(context, report, seller_page, progress)
        if not progress:
            return
        if _defer_review.get():
            report["_review_progress"] = progress
            return
        log.info("步骤:商品 %s %s，复查进度 %s/60", report["商品ID"],
                 report.get("商品核验") or ("查询异常" if progress["errors"] else "买家页已失效"),
                 progress["attempt"])
        time.sleep(30)


# 使用既有的待核验前缀，旧版 Worker 也能识别新任务的占位。
_WEB_PENDING = _REVIEW_NOTE + "。网页提交结果待确认，请在原设备核对"


def _browser_marker(shop: str) -> Path:
    """按核验后的完整店名隔离本机渠道，和商品回执分目录存放。"""
    if not shop or not shop.strip():
        raise ValueError("缺少店铺全名")
    key = hashlib.sha256(shop.strip().encode()).hexdigest()
    return repo_root() / ".cache" / "doudian-browser-mode" / key


def _mode_client():
    # 未接入网关的单机工具继续使用原文件。已接入时禁止因网络异常切回陈旧的本机标记。
    return TaskHubClient(default_timeout=10) if _env("TASKHUB_BASE_URL") else None


def _hub_mode(client, shop, enabled=None, automatic=False):
    """CLI 和调度都在正式提交前读取同一个网关设置，任务快照不保存渠道。"""
    if not shop or not shop.strip():
        raise AutoPublishError("缺少店铺全名")
    path = "/api/admin/settings/doudian-publish-modes"
    try:
        if enabled is None:
            data = client._call("GET", path, params={"shop": shop.strip()})
        else:
            if automatic:
                path = "/api/worker/doudian-publish-modes"
            data = client._call("POST" if automatic else "PUT", path,
                                body={"shop": shop.strip(), "browser": enabled})
        if not isinstance(data, dict):
            raise ValueError("配置响应不是对象")
        if data.get("enabled") is False:
            return None  # 关闭降级时既不使用旧选择，也不能在接口拒绝后发起网页提交。
        rows = data["items"]
        if len(rows) == 1 and isinstance(rows[0]["browser"], bool):
            return rows[0]["browser"]
    except (TaskHubError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise AutoPublishError("上架渠道读写失败，请核对网关版本、连接和抖音店铺登记") from exc
    raise AutoPublishError("网关未返回唯一的店铺上架渠道")


def _browser_mode(shop: str) -> bool | None:
    client = _mode_client()
    if client:
        return _hub_mode(client, shop)
    return bool(shop and _browser_marker(shop).is_file())


def _set_browser_mode(shop: str, enabled: bool, *, automatic=False) -> None:
    client = _mode_client()
    if client:
        _hub_mode(client, shop, enabled, automatic)
        return
    marker = _browser_marker(shop)
    if enabled:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    else:
        # 幂等解除，只影响下一次选路，保留所有未核验商品。
        marker.unlink(missing_ok=True)


def _remote_pending(fields):
    note = str(get_text(fields.get("备注")) or "")
    return (get_text(fields.get("上架状态")) == "审核中"
            or any(text in note for text in (_REVIEW_NOTE, _PENDING_NOTE)))


@contextmanager
def _browser_record_lock(receipt):
    """同一条飞书记录的检查和占位必须串行，连接关闭后 MySQL 自动释放锁。"""
    with MysqlClient().connection() as (_, cursor):
        # 本机回执名已是 64 位摘要，满足 GET_LOCK 的长度限制。
        cursor.execute("SELECT GET_LOCK(%s, 0) AS acquired", (receipt.name,))
        if (cursor.fetchone() or {}).get("acquired") != 1:
            raise ValueError("其他设备正在处理该商品")
        yield


def _reserve_browser(loader, record_id, receipt):
    """在真实点击之前保存跨设备可见的待核验标记。"""
    from common.taskhub.lease import ensure_lease

    with _browser_record_lock(receipt):
        fields = loader.get_product_record(record_id)["fields"]
        if (get_text(fields.get("商品ID")) or _remote_pending(fields)
                or get_text(fields.get("上架状态")) == "已上架"):
            raise ValueError("飞书已有商品或待核验记录，请回原设备核对")
        ensure_lease()
        try:
            loader.update_publish_status(record_id, status="数据异常", remark=_WEB_PENDING)
        except FeishuLoadError:
            # 请求可能在飞书已落库后才断开。回查确认标记存在才继续，查不到就停止点击。
            latest = loader.get_product_record(record_id)["fields"]
            if get_text(latest.get("商品ID")) or get_text(latest.get("备注")) != _WEB_PENDING:
                raise


def _recover_browser_receipt(shop, record_id, pid):
    """原设备人工核对后才能恢复未知结果。恢复编号仅允许复查，绝不直接判上架成功。"""
    loader = DoudianFeishuLoader()
    receipt = _pending_receipt_path(loader, record_id, shop)
    with _browser_record_lock(receipt):
        if not _receipt_matches(receipt, "browser-pending"):
            raise AutoPublishError("本机没有该店铺和记录的网页待核验占位")
        fields = loader.get_product_record(record_id)["fields"]
        if get_text(fields.get("商品ID")) or get_text(fields.get("备注")) != _WEB_PENDING:
            raise AutoPublishError("飞书记录已变化，请先核对商品，未修改回执")
        if pid is not None:
            if not pid.isascii() or not pid.isdecimal() or int(pid) <= 0:
                raise AutoPublishError("请填写正确的商品 ID")
            temporary = receipt.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_text(pid, encoding="ascii")
            temporary.replace(receipt)
        else:
            # 仅在操作员明确确认未创建后才允许重试，不改变店铺的降级状态。
            loader.update_publish_status(record_id, status="数据异常", remark="人工核实网页未创建商品，可重试")
            receipt.unlink()


def _pending_receipt_path(loader: DoudianFeishuLoader, record_id: str, shop: str) -> Path:
    """本机按表、记录和店铺保存待核验 ID，待平台终态成功回写后再清理。"""
    key = f"{loader.app_token}\0{loader.product_table}\0{record_id}\0{shop}"
    return repo_root() / ".cache" / "doudian-pending" / hashlib.sha256(key.encode()).hexdigest()


def _receipt_matches(receipt: Path, pid: str) -> bool:
    """旧查询回来的时候，原记录可能已经对应另一件商品，写回前必须重新核对。"""
    try:
        return receipt.read_text(encoding="ascii").strip() == pid
    except (OSError, UnicodeError):
        # 文件已经释放、损坏或暂时不可读时，都不能再确认这个任务拥有当前回执。
        return False


def _clear_pending_receipt(receipt: Path | None, report: dict[str, Any], log: Any) -> bool:
    """只释放匹配商品的回执。人工确认删除时，只有实际释放回执的那次操作才能继续。"""
    if receipt is None or not _receipt_matches(receipt, str(report["商品ID"])):
        return False
    try:
        receipt.unlink()
        return True
    except OSError as exc:
        log.warning("步骤:本机回执清理失败（%s）", type(exc).__name__)
        report.setdefault("warn", []).append("本机回执清理失败，请在原设备核对")
        return False


def _save_pending_product(
    loader: DoudianFeishuLoader, record_id: str, receipt: Path, report: dict[str, Any],
) -> bool:
    """商品 ID 只暂存于本机。飞书只提示已送审，避免其他设备把空 ID 当成可重新发布。"""
    from common.taskhub.lease import ensure_lease

    log = get_logger("doudian.publish.auto")
    pid = str(report["商品ID"])
    if report.get("reconciled"):
        # 重跑只读取回执。重复写入旧 ID 或飞书备注，会覆盖其他任务刚更新的状态。
        if not _receipt_matches(receipt, pid):
            report["block"].append("原商品回执已变化，请核对最新上架任务")
            return False
        report["_pending_receipt"] = receipt
        log.info("步骤:从本机回执恢复商品 %s，仅复查原商品", pid)
        return True
    # 先在本机留一份回执。若飞书请求中断，同一台 Worker 下次拿到旧参数仍可恢复。
    try:
        receipt.parent.mkdir(parents=True, exist_ok=True)
        temporary = receipt.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(pid, encoding="ascii")
        temporary.replace(receipt)
        report["_pending_receipt"] = receipt
        if _defer_review.get():
            # 调度任务马上做首查，先留本机回执即可，直接通过时飞书只收到一次成功回填。
            return True
    except OSError as exc:
        log.warning("步骤:本机保存商品 %s 回执失败（%s），本轮中断后需人工核对", pid, type(exc).__name__)
        report.setdefault("warn", []).append("本机无法保存待核验回执，本轮中断后请核对抖店原商品")

    # 只更新备注，不发送空串或 null，避免重新送审时清掉此前已核验的商品信息。
    fields = {"备注": _REVIEW_NOTE}
    for attempt in range(3):
        ensure_lease()
        try:
            loader.client.update_record(loader.app_token, loader.product_table, record_id, fields)
        except (FeishuApiError, FeishuLoadError, RequestException, ValueError) as exc:
            # 连接异常中可能带凭据，只记录类型。网络超时也可能已写入，重试同样的字段即可。
            log.warning("步骤:商品 %s 飞书待核验备注保存失败（%s），第 %s 次", pid, type(exc).__name__, attempt + 1)
            continue
        log.info("步骤:已写入待核验备注，开始核验商品 %s", pid)
        return True

    report["记录id"] = record_id
    report.pop("_pending_receipt", None)
    report.setdefault("block", []).append(
        f"{_REVIEW_NOTE}。飞书备注保存失败，请在原设备重试核验"
    )
    return False


def _writeback_feishu(
    report: dict[str, Any],
    *,
    loader: DoudianFeishuLoader | None,
    record_id: str,
    do_submit: bool,
    update_feishu: bool,
    log: Any,
) -> dict[str, Any]:
    """只有买家详情核验通过才回填正式商品信息，失败只写状态和原因。"""
    receipt = report.pop("_pending_receipt", None)
    if not update_feishu or not record_id:
        return report
    from common.taskhub.lease import ensure_lease

    ensure_lease()
    if receipt is not None and not _receipt_matches(receipt, str(report.get("商品ID"))):
        report.setdefault("block", []).append("原商品回执已变化，已停止写回，请核对最新上架任务")
        return report
    try:
        feishu = loader or DoudianFeishuLoader()
    except FeishuLoadError as exc:
        report.setdefault("warn", []).append(f"跳过飞书回写: {exc}")
        return report

    review = report.get("商品核验")
    if report.get("block") or review in ("审核中", "审核驳回"):
        # 抖店审核中的商品只回填状态。审核驳回必须来自平台记录，超时保留审核中状态。
        status = review if review in ("审核中", "审核驳回") else "数据异常"
        remark = "; ".join(str(x) for x in report.get("block", []))[:500] or _REVIEW_NOTE
        if status == "审核中" and not report.get("block"):
            remark = _PENDING_NOTE
        if status == "审核驳回" and report.get("审核原因"):
            remark = f"审核驳回，{report['审核原因']}"
        last_exc: Exception | None = None
        for _ in range(3):
            # 重试只写同一条错误备注。若任务在网络超时期间被取消，不再继续写飞书。
            ensure_lease()
            try:
                feishu.update_publish_status(
                    record_id,
                    status=status,
                    remark=remark,
                )
                log.info("步骤:飞书回写 %s", status)
                if do_submit and status == "审核驳回":
                    # 明确驳回后允许用户修改再发。查不到、超时、回写失败仍保留原商品用于复核。
                    _clear_pending_receipt(receipt, report, log)
                last_exc = None
                break
            except (FeishuLoadError, FeishuApiError, RequestException) as exc:
                last_exc = exc
        if last_exc is not None:
            # HTTP 异常可能含完整地址和凭据，保留原始类目失败原因，仅记录回写异常类型。
            report["_writeback_failed"] = True
            report.setdefault("warn", []).append(f"飞书回写{status}失败: {type(last_exc).__name__}")
            log.warning("步骤:飞书回写%s失败 %s", status, type(last_exc).__name__)
        return report

    if do_submit and report.get("商品ID") and report.get("商品核验") in ("详情可见", "审核通过"):
        last_exc = None
        for _ in range(3):
            ensure_lease()
            try:
                feishu.update_publish_status(
                    record_id,
                    status="已上架",
                    remark="",
                    product_id=str(report.get("商品ID")),
                    product_link=str(report.get("商品链接") or ""),
                    publish_time_ms=int(time.time() * 1000),
                )
                report.setdefault("ok", []).append("飞书已回写已上架")
                log.info("步骤:飞书回写 已上架 商品ID=%s", report.get("商品ID"))
                _clear_pending_receipt(receipt, report, log)
                last_exc = None
                break
            except (FeishuLoadError, FeishuApiError, RequestException) as exc:
                last_exc = exc
        if last_exc is not None:
            # 平台已经生成商品 ID。回写失败只告警，不能把本单改成失败再重跑。
            report["_writeback_failed"] = True
            report.setdefault("warn", []).append(f"飞书回写已上架失败: {type(last_exc).__name__}")
            log.warning("步骤:飞书回写已上架失败 %s", type(last_exc).__name__)
    return report


def publish_from_task_params(
    task_params: dict[str, Any],
    *,
    loader: DoudianFeishuLoader | None = None,
    cdp_url: str | None = None,
    asset_dir: str | Path | None = None,
    do_submit: bool = True,
    enable_spec_code: bool = False,
    use_spec_db: bool = False,
    update_feishu: bool = True,
    write_db: bool = True,
    prefer_local_assets: bool = False,
    ensure_login: bool = True,
    login_phone: str | None = None,
    shop: str | None = None,
    browser: DoudianPublishBrowser | None = None,
    close_browser: bool | None = None,
    anti_risk: AntiRiskConfig | dict[str, Any] | None = None,
    freight_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """用任务参数上架一单（对照 process47，用时补数）。

    ``browser`` 复用
    ---------------
    - 不传：本函数自行 ``open``，默认结束时 ``close``（once 模式）
    - 传入：复用已开首页；默认**不关**（loop 模式由外层统一关）

    成功后立刻 ``write_one_published_to_db``（可用 ``write_db=False`` 跳过）。
    队列 ``task_params`` **不必**预写本地路径 / 规格明细 / 上架属性。
    """
    log = get_logger("doudian.publish.auto")
    if not isinstance(task_params, dict) or not task_params:
        raise AutoPublishError("task_params 必须是非空对象")

    risk_cfg = (
        anti_risk
        if isinstance(anti_risk, AntiRiskConfig)
        else load_anti_risk_config(
            anti_risk if isinstance(anti_risk, dict) else None
        )
    )
    product = dict(task_params)
    record_id = _record_id_of(product)
    # 上架必须以本单指定的店铺为准，缺字段时由校验步骤拦截。
    target_shop = resolve_shop_name(shop, product.get("shop"), product, env_fallback=False)
    log.info(
        "步骤:开始上架 记录id=%s 链接编号=%s 上架状态=%s",
        record_id or "-",
        product.get("链接编号") or "-",
        product.get("上架状态") or "-",
    )

    status = str(product.get("上架状态") or "")
    if status == "已上架" and not product.get("_force_republish"):
        log.info("步骤:跳过 已上架")
        return {
            "ok": ["已上架，跳过"],
            "warn": [],
            "block": [],
            "skipped": True,
            "记录id": record_id,
            "published_specs": [],
        }
    # 飞书文本可能是纯字符串，也可能是带 text 的列表。商品 ID 始终按字符串处理，避免长整数精度丢失。
    existing_id = str(get_text(product.get("商品ID")) or "").strip()
    receipt = None
    recovered_locally = False
    if do_submit and update_feishu and record_id:
        loader = loader or DoudianFeishuLoader()
        receipt = _pending_receipt_path(loader, record_id, target_shop)
        # 调度重试可能沿用创建任务时的旧快照，先查跨设备可见的飞书回执，再查本机未传完的回执。
        if not existing_id and not product.get("_force_republish"):
            fields = loader.get_product_record(record_id).get("fields") or {}
            existing_id = str(get_text(fields.get("商品ID")) or "").strip()
            if not existing_id and receipt.is_file():
                existing_id = receipt.read_text(encoding="ascii").strip()
                if existing_id == "browser-pending":
                    raise AutoPublishError("网页提交结果未知，请在原设备核对后使用 publish-receipt 处理")
                if not existing_id.isdigit() or int(existing_id) <= 0:
                    raise AutoPublishError("本机商品回执无效，请先核对原商品，勿重复发布")
                recovered_locally = True
            if not existing_id and (_remote_pending(fields) or get_text(fields.get("上架状态")) == "已上架"):
                raise AutoPublishError("飞书已有待核验记录，请回到原设备复查，勿重复发布")
        elif product.get("_force_republish"):
            # 强制重发也不能覆盖结果未知的网页提交。
            if receipt.is_file() and _receipt_matches(receipt, "browser-pending"):
                raise AutoPublishError("网页提交结果未知，请在原设备核对")
            if _WEB_PENDING in str(get_text(loader.get_product_record(record_id)["fields"].get("备注")) or ""):
                raise AutoPublishError("网页提交结果未知，请在原设备核对")
    reconcile = existing_id.isdigit() and int(existing_id) > 0 and not product.get("_force_republish")

    cdp = resolve_cdp_url(cdp_url, _env("DOUDIAN_CHROME_CDP"))
    _ = cdp  # 兼容旧入参；主路径已改走日常 Chrome profile

    own_browser = browser is None
    publish_browser = browser
    if close_browser is None:
        close_browser = own_browser

    asset_root: Path | None = None
    report: dict[str, Any] = {"ok": [], "warn": [], "block": []}

    try:
        if publish_browser is None:
            try:
                publish_browser = DoudianPublishBrowser()
                publish_browser.open()
            except BrowserLoginError as exc:
                raise AutoPublishError(str(exc)) from exc

        assert publish_browser is not None

        try:
            _verify_publish_shop(publish_browser, target_shop, login=ensure_login, login_phone=login_phone)
        except BrowserLoginError as exc:
            raise AutoPublishError(str(exc)) from exc

        if reconcile:
            report["reconciled"] = True
            attach_product_identity(report, existing_id)
            if recovered_locally and not _save_pending_product(loader, record_id, receipt, report):
                return report
            _verify_product_page(publish_browser.context, report, publish_browser.page)
            return _finish_publish(report, product, loader, record_id, do_submit, update_feishu, write_db, log)

        need_specs = not (
            isinstance(product.get("规格模板_list"), dict)
            and product.get("规格模板_list")
        )
        need_attrs = not (
            isinstance(product.get("上架属性"), dict) and product.get("上架属性")
        )
        if need_specs or need_attrs:
            log.info(
                "步骤:补齐飞书字段 need_attrs=%s need_specs=%s",
                need_attrs,
                need_specs,
            )
            try:
                feishu = loader or DoudianFeishuLoader()
            except FeishuLoadError as exc:
                raise AutoPublishError(str(exc)) from exc
            cmap: dict[str, list[Any]] = {}
            if use_spec_db and enable_spec_code:
                try:
                    cmap = load_spec_code_map()
                except Exception as exc:  # noqa: BLE001
                    raise AutoPublishError(f"读规格编号库失败: {exc}") from exc
            try:
                if need_attrs:
                    product = feishu.ensure_product_attrs(product)
                if need_specs:
                    product = feishu.ensure_product_specs(
                        product,
                        spec_code_map=cmap,
                        enable_code=enable_spec_code,
                    )
                loader = feishu
            except FeishuLoadError as exc:
                raise AutoPublishError(str(exc)) from exc

        log.info("步骤:准备素材 prefer_local=%s", prefer_local_assets)
        try:
            asset_root = prepare_product_assets(
                product,
                work_dir=asset_dir,
                prefer_local=prefer_local_assets,
            )
        except AssetError as exc:
            raise AutoPublishError(str(exc)) from exc
        log.info("步骤:素材就绪 root=%s", asset_root)

        # 先返回标准阻断报告，让 Worker 按失败上报，飞书沿用已有租约校验和重试机制。
        # 下载完成后先检查整个白底图目录，让两个发布渠道在上传前共用同一条报错和飞书回写路径。
        white_dir = asset_root / (product.get("folders") or {}).get("white", DEFAULT_FOLDERS["white"])
        errors = validate_main_image_aspects(pc_paths=[], phone_paths=[], white_paths=list_images(white_dir))
        binding_error = "；".join(errors) or _spec_binding_error(product, asset_root)
        if binding_error:
            log.error("步骤:%s", binding_error)
            report["block"].append(binding_error)
            report.update({"记录id": record_id, "asset_root": str(asset_root), "published_specs": []})
            return _writeback_feishu(
                report, loader=loader, record_id=record_id, do_submit=do_submit,
                update_feishu=update_feishu, log=log,
            )

        # 下载和解压期间用户可能手动切店。正式上架在采集签名和 Cookie 前只核对，不切换账号。
        if do_submit:
            _verify_publish_shop(publish_browser, target_shop, login=False)
        mode = _browser_mode(target_shop) if do_submit else None
        browser_submit = mode is True
        if browser_submit and (receipt is None or existing_id or receipt.exists()):
            raise AutoPublishError("本店已降级，网页提交需要飞书记录、开启回写且没有待核验商品")
        log.info("步骤:创建页采签，提交渠道=%s", "网页" if browser_submit else "API")
        risk = DoudianBrowserRiskSession.from_page(
            publish_browser.page,
            browser=publish_browser.context,
        )
        with risk:
            try:
                risk.sync_session_cookies()
                signs = risk.harvest_risk_params()
                log.info(
                    "步骤:采签完成 has_msToken=%s has_a_bogus=%s",
                    bool(signs.get("msToken")),
                    bool(signs.get("a_bogus")),
                )
            except BrowserRiskError as exc:
                raise AutoPublishError(str(exc)) from exc

            freight_cfg = load_freight_config(freight_config)
            log.info(
                "步骤:publish_product do_submit=%s freight_id=%s map_n=%s",
                do_submit,
                freight_cfg.get("freight_id") or "-",
                len(freight_cfg.get("运费模版映射") or {}),
            )
            # 在任务编排层显式传入天数，避免平台表单的默认值覆盖业务约定。
            delivery_days = _stock_delivery_days(product)
            log.info("步骤:现货发货时效 delivery_delay_day=%s", delivery_days)
            report = publish_product(
                {**product, "delivery_delay_day": delivery_days},
                asset_dir=asset_root,
                ms_token=signs.get("msToken"),
                a_bogus=signs.get("a_bogus"),
                execute_js=make_execute_js(risk),
                do_submit=do_submit,
                # 对齐影刀网页流程：有匹配图才为对应 SKU 写入图片。
                include_sku_pic=True,
                report_dir=asset_root.parent,
                anti_risk=risk_cfg,
                config=freight_cfg,
                browser_submit=browser_submit,
            )
        # 仅流水线确认通道明确拒绝时才会交出表单。验证码、禁止发布或响应不明都不会重提。
        form = report.pop("_web_form", None)
        if (form and do_submit and mode is not None and (browser_submit or report.get("risk_blocked"))
                and not report.get("商品ID") and not report.get("product_id") and not report.get("add_resp")):
            from ._browser_publish import _publish_page

            if not browser_submit and report.get("risk_blocked"):
                _set_browser_mode(target_shop, True, automatic=True)
                log.warning("步骤:该店已降级，后续商品使用网页提交")
            if receipt is None or existing_id or receipt.exists():
                report["block"].append("网页提交需要飞书记录、开启回写且没有待核验商品")
                return report
            report["publish_mode"] = "browser"
            form["reserve"] = lambda: _reserve_browser(loader, record_id, receipt)
            try:
                _verify_publish_shop(publish_browser, target_shop, login=False)
                pid = _publish_page(publish_browser.page, target_shop, receipt, form)
            except LeaseLost:
                raise
            except Exception as exc:
                detail = str(exc) if type(exc) is ValueError else type(exc).__name__
                report["block"].append(f"网页发布未完成（{detail}）")
                report["hint"] = "请核对店铺商品和页面提示，勿重复发布"
                if receipt.exists() or form.get("reserving"):
                    # 占位冲突或点击结果不明时，不能用普通失败备注覆盖其他设备的待核验标记。
                    dump_report(report, asset_root.parent)
                    return report
            else:
                attach_product_identity(report, pid)
                report["block"].clear()
                for key in ("risk_blocked", "risk_reason", "hint"):
                    report.pop(key, None)
                report["ok"].append(f"官方网页已提交商品 {pid}")
        if do_submit and report.get("商品ID") and not report.get("block"):
            # 核验可能等待几十分钟，其他 Worker 必须能在此之前读到同一个商品 ID。
            if receipt is not None and not _save_pending_product(loader, record_id, receipt, report):
                return report
            _verify_product_page(publish_browser.context, report, publish_browser.page)
    finally:
        if close_browser and publish_browser is not None:
            publish_browser.close()

    report["asset_root"] = str(asset_root) if asset_root else ""
    result = _finish_publish(report, product, loader, record_id, do_submit, update_feishu, write_db, log)
    if result.get("publish_mode") == "browser" and asset_root:
        # 写最终核验状态，不把调度交接参数和本机占位对象写进报告。
        summary = {k: result[k] for k in ("ok", "block", "warn", "商品ID", "商品核验", "publish_mode",
                                         "hint", "记录id", "商品链接") if k in result}
        try:
            result["report_path"] = str(dump_report(summary, asset_root.parent))
        except OSError:
            # 报告文件故障不能把已核验、已回写的成功订单变成可重试的失败任务。
            result.setdefault("warn", []).append("网页提交报告未能保存，请检查素材目录权限")
    return result


def _finish_publish(report, product, loader, record_id, do_submit, update_feishu, write_db, log):
    """首次提交与按商品 ID 复查共用回写规则，防止未核验的商品进入成功库。"""
    report["记录id"] = record_id
    progress = report.pop("_review_progress", None)
    if progress and not report.get("block"):
        # 下游只需要写库字段和原提交回执，避免把素材凭据、浏览器上下文或本机路径传给网关。
        fields = ("链接编号", "销售渠道", "销售产品", "渠道类目-可选", "渠道类目", "销售店铺", "运费模版",
                  "属性模版表", "属性模版名称", "规格模版名称", "完整类目", "品牌", "链接长标题", "产品短标题",
                  "规格模板_list", "shop", "记录id")
        report["pending_review"] = {
            "product_id": str(report["商品ID"]), "product_url": build_product_link(report["商品ID"]),
            "record_id": record_id, "shop": resolve_shop_name(product.get("shop"), None, product, env_fallback=False),
            "product": {key: product[key] for key in fields if key in product}, "progress": progress,
            # 从飞书已有 ID 发起的复查可能从未落本机文件，只有确实落盘的任务才要求文件仍存在。
            "requires_receipt": "_pending_receipt" in report,
        }
        report["published_specs"] = []
        if report.get("商品核验") == "审核中":
            _writeback_feishu(report, loader=loader, record_id=record_id, do_submit=do_submit,
                              update_feishu=update_feishu, log=log)
            # 仅在写入成功后停止补写，避免初次飞书超时导致整段审核期状态空白。
            progress["pending_written"] = not report.get("_writeback_failed") and bool(update_feishu and record_id)
        report.pop("_pending_receipt", None)
        if report.get("block"):
            report.pop("pending_review", None)
            return report
        log.info("步骤:已提交商品，后续由抖店审核查询任务确认结果")
        return report
    # 提交接口返回 ID 只说明平台已接收。核验缺失时要阻止任务成功、规格登记和写库。
    if do_submit and report.get("商品ID") and not report.get("block") and report.get("商品核验") not in ("详情可见", "审核通过"):
        report.setdefault("block", []).append(f"{_REVIEW_NOTE}。未确认商品发布结果")
    if report.get("商品核验"):
        log.info("步骤:商品核验 %s 商品ID=%s", report["商品核验"], report["商品ID"])
    report["published_specs"] = (
        collect_spec_rows_from_product(product)
        if not report.get("block") and (report.get("商品ID") or not do_submit)
        else []
    )
    log.info(
        "步骤:流水线结束 block=%s warn=%s 商品ID=%s",
        len(report.get("block") or []),
        len(report.get("warn") or []),
        report.get("商品ID") or "-",
    )

    report = _writeback_feishu(
        report,
        loader=loader,
        record_id=record_id,
        do_submit=do_submit,
        update_feishu=update_feishu,
        log=log,
    )

    # 成功库与飞书共用商品核验结果。禁用飞书回写时也必须核验。
    if (
        write_db
        and do_submit
        and report.get("商品ID")
        and report.get("商品核验") in ("详情可见", "审核通过")
        and not report.get("block")
    ):
        try:
            db_stats = write_one_published_to_db(
                product,
                product_link=str(report.get("商品链接") or ""),
            )
            report.setdefault("ok", []).append(
                f"MySQL已写本单 products={db_stats.get('products')} "
                f"specs={db_stats.get('specs')}"
            )
            log.info(
                "步骤:本单写库完成 products=%s specs=%s 链接编号=%s",
                db_stats.get("products"),
                db_stats.get("specs"),
                product.get("链接编号") or "-",
            )
        except DbError as exc:
            report.setdefault("warn", []).append(f"本单写库失败: {exc}")
            log.warning("步骤:本单写库失败（不阻断）: %s", exc)

    # once 模式也打标；阻塞等人由外层 loop 统一做（避免双重 wait）
    apply_risk_flags(report)
    return report


def publish_one_record(
    record_id: str,
    *,
    loader: DoudianFeishuLoader | None = None,
    cdp_url: str | None = None,
    asset_dir: str | Path | None = None,
    do_submit: bool = True,
    enable_spec_code: bool = False,
    use_spec_db: bool = True,
    ensure_login: bool = True,
    login_phone: str | None = None,
    shop: str | None = None,
    freight_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """兼容：按飞书 record_id 拉「当前商品」再上架。"""
    feishu = loader or DoudianFeishuLoader()
    spec_code_map: dict[str, list[Any]] = {}
    if use_spec_db:
        try:
            spec_code_map = load_spec_code_map()
        except Exception as exc:  # noqa: BLE001
            spec_code_map = {}
            _ = exc

    try:
        product = feishu.load_product_for_publish(
            record_id,
            spec_code_map=spec_code_map,
            enable_code=enable_spec_code,
        )
    except FeishuLoadError as exc:
        raise AutoPublishError(str(exc)) from exc

    return publish_from_task_params(
        product,
        loader=feishu,
        cdp_url=cdp_url,
        asset_dir=asset_dir,
        do_submit=do_submit,
        enable_spec_code=False,
        use_spec_db=False,
        update_feishu=True,
        ensure_login=ensure_login,
        login_phone=login_phone,
        shop=shop,
        freight_config=freight_config,
    )


def run_auto_publish_loop(
    *,
    channel: str | None = None,
    shop: str | None = None,
    consumer: str | None = None,
    cdp_url: str | None = None,
    asset_dir: str | Path | None = None,
    wait_seconds: float = 5,
    max_tasks: int = 0,
    do_submit: bool = True,
    enable_spec_code: bool = False,
    ensure_login: bool = True,
    write_db: bool = True,
    exit_when_empty: bool = False,
    anti_risk: AntiRiskConfig | dict[str, Any] | None = None,
    freight_config: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """循环取任务并上架。

    - ``max_tasks=0``：不限制单数
    - ``exit_when_empty=False``（默认）：队列空时保持浏览器登录，继续轮询
    - ``exit_when_empty=True``：队列空则结束（旧行为）
    - 防风控：单间随机间隔；命中发品通道风控则阻塞等人 ``continue``

    浏览器在循环外打开/关闭；每单：飞书回写 → MySQL 写本单 → ack。
    """
    log = get_logger("doudian.publish.auto")
    risk_cfg = (
        anti_risk
        if isinstance(anti_risk, AntiRiskConfig)
        else load_anti_risk_config(
            anti_risk if isinstance(anti_risk, dict) else None
        )
    )
    channel = (channel or _env("DOUDIAN_PUBLISH_CHANNEL") or "抖音").strip()
    shop = (shop or _env("DOUDIAN_PUBLISH_SHOP")).strip()
    consumer = (
        consumer or _env("DOUDIAN_PUBLISH_CONSUMER") or "doudian-auto"
    ).strip()
    if not shop:
        raise AutoPublishError("缺少店铺名 DOUDIAN_PUBLISH_SHOP")

    cdp = resolve_cdp_url(cdp_url, _env("DOUDIAN_CHROME_CDP"))
    _ = cdp
    log.info(
        "步骤:队列循环开始 channel=%s shop=%s consumer=%s exit_when_empty=%s "
        "wait=%ss anti_risk=%s interval=%.0f–%.0fs",
        channel,
        shop,
        consumer,
        exit_when_empty,
        wait_seconds,
        risk_cfg.enabled,
        risk_cfg.interval_min_sec,
        risk_cfg.interval_max_sec,
    )

    hub = TaskHubClient()
    loader = DoudianFeishuLoader()
    reports: list[dict[str, Any]] = []
    n = 0

    # 循环前：读规格编号库（失败不阻断；enable_spec_code 时才真正用到）
    spec_code_map: dict[str, list[Any]] = {}
    try:
        spec_code_map = load_spec_code_map()
        log.info("步骤:已读上架规格信息表 templates=%s", len(spec_code_map))
    except Exception as exc:  # noqa: BLE001
        log.warning("步骤:读上架规格信息表失败（继续）: %s", exc)

    publish_browser: DoudianPublishBrowser | None = None
    try:
        log.info("步骤:打开抖店首页（浏览器跨任务复用）")
        try:
            publish_browser = DoudianPublishBrowser()
            publish_browser.open()
            rpa_action(publish_browser.page.goto,
                resolve_home_url(),
                wait_until="domcontentloaded",
                timeout=60_000,
            )
        except BrowserLoginError as exc:
            raise AutoPublishError(str(exc)) from exc
        log.info("步骤:首页已打开 url=%s", publish_browser.page.url)

        while True:
            if max_tasks and n >= max_tasks:
                break

            # 整轮任务包在 try 里：单笔失败只记日志/ack，不退出循环
            task: dict[str, Any] | None = None
            record_id = ""
            task_params: dict[str, Any] | None = None
            report: dict[str, Any] | None = None
            lease_keeper = None
            try:
                try:
                    task = hub.take_task(
                        channel, shop, consumer, wait_seconds=wait_seconds
                    )
                except TaskHubError as exc:
                    log.warning("步骤:取任务失败，稍后继续: %s", exc)
                    continue

                if not task:
                    if exit_when_empty:
                        log.info("步骤:队列空，结束 n=%s", n)
                        break
                    # 保持登录：take_task 已按 wait_seconds 阻塞等待；空则继续轮询
                    log.info(
                        "步骤:队列空，保持登录继续轮询 n=%s wait=%ss",
                        n,
                        wait_seconds,
                    )
                    continue

                lease_keeper = None
                product_run_id = str(task.get("run_id") or "").strip()
                if product_run_id:
                    def _renew_product(
                        task_id: str = str(task.get("task_id") or ""),
                        token: str = product_run_id,
                    ) -> None:
                        try:
                            hub.renew_product_lease(task_id, token)
                        except TaskHubError as renew_exc:
                            log.warning("步骤:商品续租失败 %s", renew_exc)

                    lease_keeper = LeaseKeeper(
                        _renew_product, interval_sec=renew_interval_seconds()
                    )
                    lease_keeper.__enter__()

                record_id = str(task.get("record_id") or "").strip()
                if not record_id:
                    log.warning(
                        "步骤:取到任务但无 record_id，跳过并继续 task_id=%s",
                        task.get("task_id") or "-",
                    )
                    try:
                        hub.ack_task(task, ok=False, error="缺少 record_id")
                    except Exception:  # noqa: BLE001
                        pass
                    reports.append(
                        {
                            "ok": [],
                            "warn": [],
                            "block": ["缺少 record_id"],
                            "记录id": "",
                            "task_id": task.get("task_id"),
                        }
                    )
                    continue

                n += 1
                log.info(
                    "步骤:取到任务 n=%s task_id=%s link_no=%s record_id=%s",
                    n,
                    task.get("task_id") or "-",
                    task.get("link_no") or "-",
                    record_id,
                )
                log.info(
                    "步骤:按 record_id 查飞书构建上架参数 record_id=%s",
                    record_id,
                )
                task_params = build_task_params_from_queue_task(
                    task,
                    loader=loader,
                    spec_code_map=spec_code_map,
                    enable_code=enable_spec_code,
                )
                log.info(
                    "步骤:飞书上架参数就绪 链接编号=%s 销售产品=%s 规格n=%s 属性n=%s 状态=%s",
                    task_params.get("链接编号") or "-",
                    task_params.get("销售产品") or "-",
                    len(task_params.get("规格模板_list") or {})
                    if isinstance(task_params.get("规格模板_list"), dict)
                    else 0,
                    len(task_params.get("上架属性") or {})
                    if isinstance(task_params.get("上架属性"), dict)
                    else 0,
                    task_params.get("上架状态") or "-",
                )

                # 已上架：ack 成功并继续下一单（对齐 process70）
                if str(task_params.get("上架状态") or "") == "已上架":
                    try:
                        hub.ack_task(task, ok=True, error="已上架")
                    except Exception as ack_exc:  # noqa: BLE001
                        log.warning("步骤:ack已上架失败: %s", ack_exc)
                    reports.append(
                        {
                            "ok": ["已上架，跳过"],
                            "warn": [],
                            "block": [],
                            "skipped": True,
                            "记录id": record_id,
                        }
                    )
                    continue

                task_shop = resolve_shop_name(
                    task.get("shop"),
                    task_params.get("shop"),
                    task_params.get("销售店铺"),
                    shop,
                )
                report = publish_from_task_params(
                    task_params,
                    loader=loader,
                    cdp_url=cdp,
                    asset_dir=asset_dir,
                    do_submit=do_submit,
                    ensure_login=ensure_login,
                    write_db=write_db,
                    shop=task_shop or None,
                    browser=publish_browser,
                    close_browser=False,
                    anti_risk=risk_cfg,
                    freight_config=freight_config,
                )

                ok = not report.get("block") and (
                    report.get("skipped")
                    or report.get("商品ID")
                    or not do_submit
                )
                try:
                    hub.ack_task(
                        task,
                        ok=bool(ok),
                        error="; ".join(report.get("block") or [])
                        if not ok
                        else "",
                    )
                except Exception as ack_exc:  # noqa: BLE001
                    log.warning("步骤:ack失败（不阻断循环）: %s", ack_exc)
                    report.setdefault("warn", []).append(f"ack失败: {ack_exc}")
                reports.append(report)

                # 发品通道风控：立即阻塞，等人 continue（不解阻不继续发）
                if risk_cfg.enabled and risk_cfg.block_on_risk:
                    apply_risk_flags(report)
                    if report.get("risk_blocked"):
                        wait_for_human_risk_unblock(
                            reason=str(
                                report.get("risk_reason")
                                or "; ".join(report.get("block") or [])
                            )
                        )

                # 单间随机间隔 45–75 秒，再逛列表/刚上架详情，然后才下一单上传
                sleep_publish_interval(
                    risk_cfg, do_submit=do_submit, log=log
                )
                if publish_browser is not None:
                    browse_before_next_product(
                        publish_browser.page,
                        cfg=risk_cfg,
                        product_id=str(
                            report.get("商品ID") or report.get("product_id") or ""
                        )
                        or None,
                        log=log,
                    )
            except Exception as exc:  # noqa: BLE001
                err = traceback.format_exc()
                log.exception(
                    "步骤:本单异常，继续下一单 task_id=%s record_id=%s err=%s",
                    (task or {}).get("task_id") if task else "-",
                    record_id or "-",
                    exc,
                )
                rid = record_id or _record_id_of(
                    task_params if isinstance(task_params, dict) else {}
                )
                if rid:
                    try:
                        # 老队列的异常处理也不能覆盖其他设备刚写入的待核验标记。
                        fields = loader.get_product_record(rid)["fields"]
                        if not _remote_pending(fields) and not get_text(fields.get("商品ID")):
                            loader.update_publish_status(rid, status="数据异常", remark=str(exc)[:500])
                    except Exception as write_exc:  # noqa: BLE001
                        log.warning("步骤:异常回写飞书失败 %s", write_exc)
                if task:
                    try:
                        hub.ack_task(task, ok=False, error=str(exc)[:500])
                    except Exception as ack_exc:  # noqa: BLE001
                        log.warning("步骤:异常 ack 失败 %s", ack_exc)
                fail_report = {
                    "ok": [],
                    "warn": [],
                    "block": [str(exc)],
                    "记录id": rid,
                    "task_id": (task or {}).get("task_id") if task else None,
                    "traceback": err,
                }
                reports.append(fail_report)
                if risk_cfg.enabled and risk_cfg.block_on_risk:
                    apply_risk_flags(fail_report)
                    if fail_report.get("risk_blocked"):
                        wait_for_human_risk_unblock(
                            reason=str(fail_report.get("risk_reason") or exc)
                        )
                sleep_publish_interval(
                    risk_cfg, do_submit=do_submit, log=log
                )
                if publish_browser is not None:
                    browse_before_next_product(
                        publish_browser.page,
                        cfg=risk_cfg,
                        product_id=None,
                        log=log,
                    )
                continue
            finally:
                if lease_keeper is not None:
                    lease_keeper.__exit__(None, None, None)
    finally:
        if publish_browser is not None:
            log.info("步骤:关闭浏览器")
            publish_browser.close()

    return reports


def dump_reports(reports: list[dict[str, Any]]) -> str:
    return json.dumps(reports, ensure_ascii=False, indent=2)
