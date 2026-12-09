# -*- coding: utf-8 -*-
"""任务：拼多多上架（纯接口版，从登录开始走完整闭环）。

与抖店任务的关系
----------------
``apps/doudian_publish.py`` 走「浏览器实体上架」；本任务全链路都是 HTTP：

    登录（会话探针 + 必要时浏览器登录）→ 取数（task_params / 飞书记录）
    → 图片直传 → create_new → save → submit → 线上校验 → 报告（→ 飞书回写）

入参（payload）
---------------
| 键 | 含义 |
|----|------|
| ``task_params`` | 完整商品参数（中文键，和飞书/影刀字段一致）；主路径 |
| ``record_id`` | 飞书多维表记录 ID（没给 task_params 时用它取数） |
| ``feishu_filter`` | 用公式筛一条待上架记录 |
| ``app_token`` / ``table_id`` | 飞书表定位（默认读 ``PDD_FEISHU_APP_TOKEN`` / ``PDD_FEISHU_TABLE_ID``）|
| ``do_submit`` | 是否正式提交（默认 True）；False 只存草稿 |
| ``verify`` | 是否做线上校验（默认 True）|
| ``update_feishu`` | 是否回写飞书（默认给了 record_id 就回写）|
| ``auto_login`` | Session 失效时是否自动开浏览器登录（默认 True）|
| ``cdp_url`` | CDP 地址（默认 ``CHROME_CDP`` → ``PDD_CHROME_CDP`` → 127.0.0.1:9222）|
| ``asset_dir`` | 本地图片根目录（相对路径按它解析）|
| ``report_path`` | 报告落盘位置（默认 ``pdd/.tmp/publish-<时间>.json``）|
| ``account`` | **多账号别名**（如 ``哇爱-旗舰店``）：决定用哪个店铺的 Session，并开启 Cookie 自动回写 |
| ``session_path`` | 直接指定 Session 文件（``account`` 优先；不填则用默认单账号路径）|

一次运行 = 一个商品（``mode=once``），与调度器「一条消息一个任务」一致。
"""

from __future__ import annotations

# argparse：独立 CLI。
import argparse

# functools：把 client 预绑定到 publish_from_task_params，队列循环里每单复用同一个
# 客户端（同一个 Cookie 罐），这样刷新出来的 Cookie 不会丢、也不会来回重连。
from functools import partial

# json：打印报告 / 读 task_params 文件。
import json

# random：提交成功后随机等待一段再回报。回报后 Scheduler 会立刻领下一单，
# 连着打会触发拼多多频控（54001 操作太过频繁），抖店侧同样的做法见
# apps/doudian_publish.py 的「等待 N 秒后回报任务完成」。
import random

# sys：错误输出与退出码。
import sys

# Path：文件与报告路径。
from pathlib import Path

# time：默认报告文件名带时间戳。
import time

# typing：payload 标注。
from typing import Any

from common.defaults import resolve_cdp_url
from common.envload import load_envs
from common.runlog import ensure_run_log, get_logger

from pdd.client import PddClient
from pdd.login import PddLoginError, ensure_login
from pdd.publish.auto_run import AutoRunOptions, _resolve_account_alias, auto_run
from pdd.publish.feishu import PddFeishuError, write_publish_result
from pdd.publish.pipeline import PublishError, publish_from_task_params

from .registry import register

JOB_NAME = "pdd_publish"

# 默认报告目录：与 pdd/.tmp 一致（已 gitignore），批量跑时不污染仓库根
DEFAULT_REPORT_DIR = Path("pdd/.tmp")


def _submit_flag(value):
    # Python 会把非空字符串 "false" 当成真值。提交开关严格按布尔语义处理。
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise PublishError("do_submit 必须是布尔值 true 或 false")


def _session_alias_exists(alias: str) -> bool:
    """本机是否已有该 Session 别名（文件或 accounts 登记）。"""
    text = str(alias or "").strip()
    if not text:
        return False
    try:
        from pdd.session.store import AccountStore

        return AccountStore().exists(text)
    except Exception:  # noqa: BLE001 — 探测失败当作不存在，继续走店铺名兜底
        return False


def _task_session_account(data, shop_info):
    """将任务账号映射到本机 Session 别名，保留手工指定别名的优先级。

    TaskHub 店铺账号常是 ``店铺:角色``，拼多多 Session 按店铺登记；
    子账号名解析不到文件时，再用 ``shop_info.name`` / ``shop_key`` / 顶层 ``shop`` 反查。
    即使本机还没有 Session 文件，也返回归一化后的店铺干名（``pdd_哇爱旗舰店``），
    供后续 auto_login 写到正确路径——绝不能带着冒号角色去拼文件名。
    """
    explicit = str(data.get("account") or data.get("session_account") or "").strip()
    requested = str(data.get("account_name") or data.get("子账号") or "").strip()
    catalog_accounts = shop_info.get("accounts") or []
    device = data.get("_worker_device_id")
    eligible = [
        item for item in catalog_accounts
        if isinstance(item, dict) and item.get("enabled") and item.get("account_name")
        and (not item.get("login_device_ids") or device in item["login_device_ids"])
    ]
    if requested and catalog_accounts and not any(item["account_name"] == requested for item in eligible):
        raise PublishError("任务指定的拼多多账号未启用或未绑定本机")
    account = explicit or requested or (eligible[0]["account_name"] if len(eligible) == 1 else "")
    if not account and any(data.get(key) for key in ("channel_task", "legacy_source_id", "source_task_id")):
        raise PublishError("渠道任务未收到本机可用的唯一拼多多登录账号，请核对店铺关联和设备绑定后重新复制")
    resolved = _resolve_account_alias(account) if account else None
    if resolved and _session_alias_exists(resolved):
        return resolved
    # 子账号 / 未登记别名：回退到店铺展示名 / shop_key（剥渠道后缀后反查 Session）。
    shop_candidates = [
        shop_info.get("shop_key"),
        shop_info.get("name"),
        data.get("shop"),
        (data.get("task_param") or {}).get("销售店铺") if isinstance(data.get("task_param"), dict) else None,
        (data.get("task_param") or {}).get("shop") if isinstance(data.get("task_param"), dict) else None,
    ]
    for shop in shop_candidates:
        shop_text = str(shop or "").strip()
        if not shop_text:
            continue
        shop_alias = _resolve_account_alias(shop_text)
        if shop_alias and _session_alias_exists(shop_alias):
            return shop_alias
        # 磁盘还没有文件时，也接受店铺干名别名（交给 auto_login 落盘）。
        if shop_alias and not resolved:
            resolved = shop_alias
    if not resolved and any(data.get(key) for key in ("channel_task", "legacy_source_id", "source_task_id")):
        raise PublishError("渠道任务未收到本机可用的唯一拼多多登录账号，请核对店铺关联和设备绑定后重新复制")
    return resolved or None


def _login_credentials_from_shop(data, shop_info):
    """从 TaskHub ``shop_info.accounts`` 取出本机要用的登录账号/密码/手机号。

    Session 文件按店铺登记；登录表单填的是 ``login_id``（手机号），不是
    ``哇爱旗舰店:数据员`` 这种展示名。payload 已带齐凭据时优先用，避免
    Worker 只依赖环境变量 ``PDD_LOGIN_*``（多店同机会串号）。
    """
    catalog = shop_info.get("accounts") if isinstance(shop_info, dict) else None
    catalog = catalog if isinstance(catalog, list) else []
    device = data.get("_worker_device_id")
    wanted = str(
        data.get("account_name") or data.get("account") or data.get("子账号") or ""
    ).strip()
    eligible = []
    for item in catalog:
        if not isinstance(item, dict) or not item.get("enabled"):
            continue
        devices = item.get("login_device_ids") or []
        if devices and device and device not in devices:
            continue
        eligible.append(item)
    chosen = None
    if wanted:
        for item in eligible:
            name = str(item.get("account_name") or "").strip()
            if name == wanted:
                chosen = item
                break
    if chosen is None and len(eligible) == 1:
        chosen = eligible[0]
    if not isinstance(chosen, dict):
        return None, None, None
    # 登录账号的取值（2026-12-09 杰哥定：**用账号名登录**）。
    #
    # TaskHub 的 ``accounts[]`` 里三套东西：
    #   ``account_name`` —— 账号名，子账号写成 ``哇爱旗舰店:数据员``
    #   ``login_id``     —— 登录 ID，登记成手机号
    #   ``phone``        —— 收短信的手机号
    #
    # **登录框填 ``account_name``**，不是手机号。拼多多子账号要用
    # ``店铺名:子账号名`` 这种账号名登录；填手机号只在主账号场景成立。
    #
    # 判定带冒号（半角/全角）才用账号名：主账号的 ``account_name`` 常常只是
    # 店铺名，而店铺名不是可登录的账号，那种情况仍回落到 ``login_id``。
    account_name = str(chosen.get("account_name") or "").strip()
    is_sub_account = bool(account_name) and (":" in account_name or "：" in account_name)
    if is_sub_account:
        login_id = account_name
    else:
        login_id = str(chosen.get("login_id") or chosen.get("phone") or "").strip() or None
    password = str(chosen.get("password") or "").strip() or None
    # 手机号始终取 ``phone``/``login_id``：短信二次验证要用它，与登录账号无关。
    phone = str(chosen.get("phone") or chosen.get("login_id") or "").strip() or None
    return login_id, password, phone


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """任务入口：一条 payload 发一个商品，返回带报告的结果。"""
    ensure_run_log(JOB_NAME)
    log = get_logger(JOB_NAME)

    data = dict(payload or {})
    # 飞书准备应用统一输出单数 task_param，兼容原有拼多多任务文件。
    business = data.get("task_param")
    if "task_param" in data and not isinstance(business, dict):
        raise PublishError("task_param 必须是 JSON 对象")
    business = dict(business or {})
    # 运行开关只认 payload 顶层：混进业务对象会一路带到平台表单里。
    business.pop("do_submit", None)
    business.pop("force_republish", None)
    task_params = data.get("task_params")
    if isinstance(task_params, dict):
        task_params = dict(task_params)
        task_params.pop("do_submit", None)
        task_params.pop("force_republish", None)
    record_id = str(
        data.get("record_id") or business.get("record_id") or business.get("记录id") or ""
    ).strip()
    feishu_filter = str(data.get("feishu_filter") or "").strip()
    do_submit = _submit_flag(data.get("do_submit", True))
    do_verify = bool(data.get("verify", True))
    auto_login = bool(data.get("auto_login", True))
    cdp_url = resolve_cdp_url(data.get("cdp_url") or data.get("cdp"))
    asset_dir = data.get("asset_dir")
    session_path = data.get("session_path")
    # 多账号：payload 里给 account 就走 pdd/.pdd_sessions/<别名>.json，
    # 并且本次运行里刷新的 Cookie 会实时回写该文件（PddClient 的内置能力）。
    shop_info = data.get("shop_info")
    shop_info = shop_info if isinstance(shop_info, dict) else {}
    account = _task_session_account(data, shop_info)
    if account and not session_path:
        from pdd.session.store import AccountStore

        session_path = str(AccountStore().path_for(account))
    login_account, login_password, login_phone = _login_credentials_from_shop(data, shop_info)
    app_token = data.get("app_token")
    table_id = data.get("table_id")
    update_feishu = data.get("update_feishu")

    # ── 入参三种形态（对齐抖店 apps/doudian_publish.py:151-190）──
    # ① prepared：上游 feishu_prepare_product 已经把 task_param 装配好，
    #    直接拿来上架，执行时不再查飞书（否则会重复下载素材、白等一轮 CDN）。
    # ② queue_reference：从旧渠道队列复制进来的任务，payload 里只有
    #    channel_task / source_task_id 这类引用，完整商品要在 Worker 侧现拉。
    # ③ 直接给参数：手工 / CLI / 测试，立刻上架。
    reference_keys = {"record_id", "link_no", "channel", "shop", "source_task_id"}
    queue_reference = (
        "channel_task" in data
        or bool(data.get("source_task_id") or data.get("legacy_source_id"))
        or bool(business and record_id and business.keys() <= reference_keys)
    )
    prepared = bool(data.get("prepared_upstream_task_id"))
    force_republish = data.get("force_republish") is True
    if prepared:
        task_params = business or task_params
        if not isinstance(task_params, dict) or not task_params:
            raise PublishError("已准备任务缺少可用的 task_param")
    elif queue_reference and ("channel_task" in data or not task_params):
        # 引用型任务：app 层只把 record_id 提出来，取数（含素材下载）下沉到
        # publish_from_task_params——和抖店一样，apps 层不碰飞书。
        legacy = data.get("channel_task")
        source = dict(legacy) if isinstance(legacy, dict) else {}
        for key in ("record_id", "link_no", "channel", "shop"):
            value = data.get(key) or business.get(key)
            if value:
                source[key] = value
        source["task_id"] = (
            data.get("source_task_id") or data.get("legacy_source_id") or source.get("task_id")
        )
        record_id = str(source.get("record_id") or record_id or "").strip()
        # 保持 channel_task 给下游日志/回写用，业务参数交给 pipeline 拉
        data.setdefault("channel_task", source)
        task_params = None
    elif not task_params and "task_param" in data:
        if not business and not record_id:
            raise PublishError("task_param 缺少商品参数或飞书 record_id")
        task_params = business

    log.info(
        "步骤:解析入参 do_submit=%s verify=%s record_id=%s has_task_params=%s cdp=%s account=%s",
        do_submit,
        do_verify,
        record_id or "-",
        isinstance(task_params, dict) and bool(task_params),
        cdp_url,
        account or "-",
    )

    # 统一的拼多多客户端：整个 payload 内共用一个 Cookie 罐，
    # 任何一次响应里的 Set-Cookie 都会实时落盘到 account 对应的文件。
    pdd_client = PddClient(account=account, session_path=session_path)

    # ⓪ 队列模式：与抖店一致——没给 task_params / record_id 就按 loop 消费任务网关
    mode = str(data.get("mode") or "").strip() or (
        "once" if (isinstance(task_params, dict) and task_params) or record_id or feishu_filter else "loop"
    )

    # ⓪-多账号：payload.accounts = [{alias, shop, channel, consumer}, ...]
    # 一个进程并发跑两个店铺的队列（队列按 channel+shop 隔离，互不抢单）。
    multi_accounts = data.get("accounts")
    if isinstance(multi_accounts, list) and multi_accounts:
        from pdd.queue import run_multi_account_loop

        if auto_login:
            # 只做本地 Session 检查：并发模式下不在这里开浏览器（会互相抢用户目录）
            from pdd.session.store import AccountStore

            store = AccountStore()
            for cfg in multi_accounts:
                alias = str((cfg or {}).get("alias") or "")
                if alias and not store.exists(alias):
                    log.warning("步骤:账号无 Session alias=%s（该线程会失败）", alias)
        result = run_multi_account_loop(
            multi_accounts,
            wait_seconds=float(data.get("wait_seconds") or data.get("wait") or 5),
            max_tasks=int(data.get("max_tasks") or 0),
            exit_when_empty=str(data.get("exit_when_empty", False)).strip().lower()
            in {"1", "true", "yes", "on"},
            do_submit=do_submit,
            update_feishu=True if update_feishu is None else bool(update_feishu),
            asset_dir=asset_dir,
        )
        log.info("步骤:多账号队列结束 ok=%s 账号数=%s", result.get("ok"), len(result.get("accounts") or {}))
        return {
            "job": JOB_NAME,
            "mode": "multi-account",
            "ok": bool(result.get("ok")),
            "accounts": result.get("accounts"),
        }
    if mode == "loop":
        from pdd.queue import PddQueueError, run_queue_loop

        if auto_login:
            login_summary = ensure_login(
                session_path=session_path,
                cdp_url=cdp_url,
                phone=data.get("phone") or None,
            )
            log.info("步骤:队列前登录 mode=%s", login_summary.get("mode"))
        try:
            reports = run_queue_loop(
                channel=data.get("channel"),
                shop=data.get("shop"),
                consumer=data.get("consumer"),
                wait_seconds=float(data.get("wait_seconds") or data.get("wait") or 5),
                max_tasks=int(data.get("max_tasks") or 0),
                exit_when_empty=str(data.get("exit_when_empty", False)).strip().lower()
                in {"1", "true", "yes", "on"},
                do_submit=do_submit,
                update_feishu=True if update_feishu is None else bool(update_feishu),
                asset_dir=asset_dir,
                # 把同一份 client 绑进上架函数：整轮跑批共用一个 Cookie 罐。
                publish_fn=partial(publish_from_task_params, client=pdd_client),
            )
        except PddQueueError as exc:
            raise PublishError(str(exc)) from exc
        finally:
            # 队列模式可能连跑几百单，收尾时兜底落盘一次（防抖窗口内的待写内容）。
            pdd_client.flush()
        # 空队列（reports 为空）说明「这一轮没活干」，不是失败；只有真报错才算失败
        ok = all(r.get("ok") for r in reports)
        log.info("步骤:队列结束 count=%s ok=%s", len(reports), ok)
        return {
            "job": JOB_NAME,
            "mode": "loop",
            "ok": ok,
            "reports": reports,
            "count": len(reports),
            "login": login_summary if auto_login else {"mode": "skipped"},
            "cdp_url": cdp_url,
        }

    # ① 记录 id：task_params 里可能带「记录id」（影刀表口径），取出来给回写和日志用。
    # 真正的飞书取数已经下沉到 publish_from_task_params（对齐抖店 auto 层），
    # 这里只做字段提取，不再自己调 load_task_params。
    if isinstance(task_params, dict) and task_params:
        record_id = record_id or str(
            task_params.get("记录id") or task_params.get("record_id") or ""
        )

    # 店铺与渠道由任务携带的目录资料决定（同抖店 apps/doudian_publish.py:209-214）。
    # 飞书商品里的店铺字段可能是旧值，不能让它覆盖任务指定的上架目标；
    # 这个覆盖还决定了下架时用哪个账号的 Session（上一轮「会话文件不存在」就是
    # shop 写成了别的店铺名导致的）。
    task_shop = str(
        shop_info.get("name") or data.get("shop")
        or (task_params.get("销售店铺") if isinstance(task_params, dict) else "") or ""
    ).strip().removesuffix("_拼多多").rstrip()
    task_channel = str(shop_info.get("channel") or data.get("channel") or "").strip()
    if task_shop and isinstance(task_params, dict) and task_params:
        task_params = {**task_params, "shop": task_shop, "销售店铺": task_shop}
        if task_channel:
            task_params["销售渠道"] = task_channel

    # force_republish：仅放行「已上架」商品重跑，不改提交开关（do_submit 单独控制）。
    if (
        force_republish
        and isinstance(task_params, dict)
        and str(task_params.get("上架状态") or "") == "已上架"
    ):
        log.info("步骤:重复上架测试，继续执行已上架商品 do_submit=%s", do_submit)
        task_params = {**task_params, "上架状态": "待上架", "_force_republish": True}

    # ② 上架：**唯一实现是 ``pdd.publish.auto_run.auto_run``**
    # （2026-12-05 真机跑通后收敛：取数 / 类目四级下钻 / 规格值登记 /
    #   属性模板 / 运费模板 / 素材分流 / save / submit 全在那一层）。
    # apps 层只做 payload → AutoRunOptions 的翻译，不再自己拼 PublishOptions、
    # 也不再自己 load_session——那些准备动作有一堆坑，散在 app 里迟早漏。
    report_path = data.get("report_path") or (
        DEFAULT_REPORT_DIR / f"publish-{time.strftime('%Y%m%d-%H%M%S')}.json"
    )
    run_opts = AutoRunOptions(
        # 业务参数：有就用（prepared / 直接给参数），没有就传 None 让它按 record_id 拉飞书
        task_param=task_params if (isinstance(task_params, dict) and task_params) else None,
        record_id=record_id or None,
        # 飞书定位：auto_run 取数时用；给了 task_param 时它们不生效
        app_token=app_token,
        table_id=table_id,
        feishu_filter=feishu_filter or None,
        # 店铺决定商品归属；账号决定用份 Session（多店同账号时两者不同）
        shop=task_shop or account or None,
        account=account,
        cdp_url=cdp_url,
        session_path=session_path,
        auto_login=auto_login,
        # 登录表单账号：来自 shop_info.accounts 的 login_id/password/phone，
        # 不是 Session 别名。缺 Session 时 ensure_login 用它们自动登。
        login_account=login_account or data.get("login_account"),
        login_password=login_password or data.get("login_password"),
        login_phone=login_phone or data.get("login_phone"),
        # 草稿复用：payload 给了 goods_id + commit_id 就编辑，不新建壳
        # （新建壳会在后台堆空商品，2026-12-05 连堆了两个）
        goods_id=int(data.get("goods_id") or 0) or None,
        goods_commit_id=data.get("goods_commit_id") or None,
        # 克隆路径：源商品就先把提交单复制过来再局部更新
        clone_from=int(data.get("clone_from") or 0) or None,
        clone_commit_id=data.get("clone_commit_id") or None,
        asset_dir=asset_dir,
        catalog=data.get("catalog") or None,
        do_submit=do_submit,
        verify=do_verify,
        dry_run=bool(data.get("dry_run")),
        # 渠道引用不能当作完整业务参数，否则 auto_run 会跳过飞书取数。
        payload={
            **data, "shop_info": shop_info,
            "task_param": task_params if isinstance(task_params, dict) else None,
            "force_republish": force_republish,
        },
        report_path=report_path,
        upload_interval_sec=(
            float(data.get("upload_interval_min") or 1.5),
            float(data.get("upload_interval_max") or 3.0),
        ),
    )
    report = auto_run(run_opts)
    record_id = record_id or str(report.get("record_id") or "").strip()
    login_summary = report.get("login") or {"mode": "auto_run"}
    log.info(
        "步骤:上架结束 goods_id=%s submitted=%s verify=%s",
        report.get("goods_id"),
        report.get("submitted"),
        (report.get("verify") or {}).get("state", "-"),
    )

    # 失败原因要能被 Worker 上报：scheduler/worker.py 取的是 report["block"]，
    # 只认这一个字段，缺了就把错误写成 "job ok=false"（上一轮那条
    # disp-89ca154c217d4a6a 的 last_error 就是这么丢的）。
    if not report.get("ok") and not report.get("block"):
        error = report.get("error")
        if not error:
            steps = report.get("steps") or []
            error = next(
                (s.get("error") for s in reversed(steps) if s.get("error")),
                "上架流程未通过",
            )
        report["block"] = [str(error)]

    if not do_submit and report.get("ok") and not report.get("submitted") and not report.get("skipped") and not report.get("dry_run"):
        report["draft_only"] = True

    # 提交成功后先等一段再回报：ack 之后 Scheduler 立刻领下一单，
    # 连着打会撞拼多多频控（54001）。抖店侧同样做法，见 doudian_publish.py:251。
    if report.get("ok") and do_submit and report.get("submitted"):
        delay = random.uniform(60, 120)
        log.info("步骤:平台已受理提交，等待 %.1f 秒后回报任务结果", delay)
        time.sleep(delay)

    # ④ 回写飞书（给了 record_id 且没显式关掉才做）
    feishu_result: dict[str, Any] | None = None
    should_write = update_feishu if update_feishu is not None else bool(record_id)
    pure_skip = report.get("skipped") and report.get("ok") and not report.get("reconciled")
    if should_write and record_id and not pure_skip:
        try:
            feishu_result = write_publish_result(
                record_id,
                report,
                app_token=app_token,
                table_id=table_id,
            )
            log.info("步骤:回写飞书 record_id=%s ok=%s", record_id, feishu_result.get("ok", True))
            if feishu_result.get("ok") is False and (
                report.get("submitted") or report.get("goods_id") or report.get("reconciled")
            ):
                report["ok"] = False
                report.setdefault("block", []).append(
                    feishu_result.get("warning") or "飞书回写失败，请补写，勿直接重发"
                )
        except PddFeishuError as exc:
            feishu_result = {"ok": False, "warning": str(exc)}
            log.warning("步骤:回写飞书失败 %s", exc)
            if report.get("submitted") or report.get("goods_id") or report.get("reconciled"):
                report["ok"] = False
                report.setdefault("block", []).append(f"飞书回写失败，请补写，勿直接重发: {exc}")

    return {
        "job": JOB_NAME,
        "mode": "once",
        "ok": bool(report.get("ok")),
        "report": report,
        "login": login_summary,
        "feishu": feishu_result,
        "goods_id": report.get("goods_id"),
        "cdp_url": cdp_url,
    }


# replace=True：``python -m apps.pdd_publish`` 会把本模块作为 ``__main__`` 再导入一次，
# 与 ``apps.registry`` 里的自动发现各注册一遍（两个不同的函数对象），不加这个开关会报
# 「任务已注册」。用 replace 让后注册的那份生效，两条入口都能跑。
register(JOB_NAME, run, replace=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m apps.pdd_publish",
        description="拼多多纯接口上架：登录 → 传图 → 建壳 → 保存 → 提交 → 校验",
    )
    p.add_argument("--task-params-file", default=None, help="含完整商品参数的 JSON 文件")
    p.add_argument("--record-id", default=None, help="飞书多维表 record_id")
    p.add_argument("--feishu-filter", default=None, help='飞书筛选公式，如 CurrentValue.[上架状态] = "待上架"')
    p.add_argument("--app-token", default=None)
    p.add_argument("--table-id", default=None)
    p.add_argument("--cdp", default=None, help="默认见 common.defaults / PDD_CHROME_CDP")
    p.add_argument("--session", default=None, help="自定义 Session 路径")
    p.add_argument(
        "-A", "--account", default=None, metavar="ALIAS",
        help="多账号别名（pdd/.pdd_sessions/<别名>.json），Cookie 会实时回写",
    )
    p.add_argument("--clone-from", type=int, default=None, dest="clone_from",
                   help="克隆路径：源商品 goods_id（在售商品；继承详情图/素材/短标题）")
    p.add_argument("--clone-commit-id", default=None, dest="clone_commit_id",
                   help="克隆路径：源商品 goods_commit_id（建议给）")
    p.add_argument("--asset-dir", default=None)
    p.add_argument("--report", default=None, help="报告落盘路径")
    # 草稿复用：给这两个就编辑已有草稿，不新建壳（新建会在后台堆空商品）
    p.add_argument("--goods-id", type=int, default=None, dest="goods_id",
                   help="编辑已有草稿的 goods_id")
    p.add_argument("--commit-id", default=None, dest="goods_commit_id",
                   help="编辑已有草稿的 goods_commit_id")
    p.add_argument("--catalog", default=None,
                   help="完整类目 A>B>C（覆盖商品数据里的；类目下钻失败时用它兜底）")
    p.add_argument("--dry-run", action="store_true",
                   help="只生成 body 落盘核对，不上传图片、不保存、不提交")
    p.add_argument("--no-submit", action="store_true",
                   help="保存草稿但不提交（自动生成的草稿会在后台留着）")
    p.add_argument("--skip-login", action="store_true", help="跳过登录（直接复用本地 Session）")
    p.add_argument("--no-verify", action="store_true", help="不做线上校验")
    p.add_argument("--no-feishu-update", action="store_true", help="不回写飞书")
    # —— 队列模式（与抖店一致）——
    p.add_argument("--loop", action="store_true", help="消费任务网关队列（不传 record/task_params 时默认）")
    p.add_argument("--channel", default=None, help="平台名，默认 PDD_PUBLISH_CHANNEL 或 拼多多")
    p.add_argument("--shop", default=None, help="店铺名，默认 PDD_PUBLISH_SHOP")
    p.add_argument("--consumer", default=None, help="消费者标识，默认 PDD_PUBLISH_CONSUMER 或 pdd-auto")
    p.add_argument("--wait", type=float, default=5, help="长轮询等待秒数")
    p.add_argument("--max-tasks", type=int, default=0, help="最多处理几单，0 不限")
    p.add_argument("--exit-when-empty", action="store_true", help="队列空就退出（默认持续轮询）")
    return p


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：走 ``run_job``，自动落盘运行日志（``logs/pdd_publish/``）。"""
    load_envs("pdd")
    from .registry import ensure_builtin_jobs_loaded, run_job

    ensure_builtin_jobs_loaded()
    args = build_parser().parse_args(argv)

    # --task-params-file 支持两种形态：
    #   ① 纯 task_param（只有商品字段）→ 当 task_params 用；
    #   ② 上游准备节点产出的整包（含 task_param / shop_info / record_id）
    #      → 整包当 payload，否则会丢掉店铺名和记录 id。
    task_params = None
    payload_file: dict[str, Any] = {}
    if args.task_params_file:
        path = Path(args.task_params_file)
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            print("task-params-file 根节点须为对象", file=sys.stderr)
            return 2
        if any(k in loaded for k in ("task_param", "shop_info", "record_id")):
            payload_file = loaded
        else:
            task_params = loaded

    payload: dict[str, Any] = {
        "task_params": task_params,
        "record_id": args.record_id or payload_file.get("record_id"),
        "feishu_filter": args.feishu_filter,
        "app_token": args.app_token,
        "table_id": args.table_id,
        "cdp_url": args.cdp,
        "session_path": args.session,
        "account": args.account,
        "shop_info": payload_file.get("shop_info"),
        "task_param": payload_file.get("task_param"),
        "clone_from": args.clone_from,
        "clone_commit_id": args.clone_commit_id,
        "asset_dir": args.asset_dir,
        "catalog": args.catalog,
        "goods_id": args.goods_id,
        "goods_commit_id": args.goods_commit_id,
        "report_path": args.report,
        # --no-submit 只存草稿；--dry-run 连草稿都不存
        "do_submit": not (args.no_submit or args.dry_run),
        "dry_run": bool(args.dry_run),
        "verify": not args.no_verify,
        "auto_login": not args.skip_login,
        "channel": args.channel,
        "shop": args.shop,
        "consumer": args.consumer,
        "wait_seconds": args.wait,
        "max_tasks": args.max_tasks,
        "exit_when_empty": bool(args.exit_when_empty),
    }
    if args.loop:
        payload["mode"] = "loop"
    if args.no_feishu_update:
        payload["update_feishu"] = False

    from common.runlog import current_log_path

    try:
        result = run_job(JOB_NAME, payload)
    except (PublishError, PddLoginError, PddFeishuError) as exc:
        print(f"{JOB_NAME} failed: {exc}", file=sys.stderr)
        if current_log_path():
            print(f"log_file={current_log_path()}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI 边界统一转退出码
        print(f"{JOB_NAME} failed: {exc}", file=sys.stderr)
        if current_log_path():
            print(f"log_file={current_log_path()}", file=sys.stderr)
        return 1

    if current_log_path():
        print(f"log_file={current_log_path()}", file=sys.stderr)
    print(json.dumps(result.get("report") or result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
