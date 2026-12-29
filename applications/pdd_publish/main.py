# -*- coding: utf-8 -*-
"""任务：拼多多上架（纯接口版，从登录开始走完整闭环）。

与抖店任务的关系
----------------
``applications/doudian_publish/main.py`` 走「浏览器实体上架」；本任务全链路都是 HTTP：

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

# 直接执行模块会绕过版本选择和试跑检查，明确以非零退出码提示旧脚本迁移。
if __name__ == "__main__":
    raise SystemExit("请使用 python -m taskhub_sdk run 任务文件.json")

# functools：把 client 预绑定到 publish_from_task_params，队列循环里每单复用同一个
# 客户端（同一个 Cookie 罐），这样刷新出来的 Cookie 不会丢、也不会来回重连。

# random：提交成功后随机等待一段再回报。回报后 Scheduler 会立刻领下一单，
# 连着打会触发拼多多频控（54001 操作太过频繁），抖店侧同样的做法见
# applications/doudian_publish/main.py 的「等待 N 秒后回报任务完成」。
import random

# Path：文件与报告路径。
from pathlib import Path

# time：默认报告文件名带时间戳。
import time

# typing：payload 标注。
from typing import Any

from taskhub_core.defaults import resolve_cdp_url
from taskhub_core.runlog import ensure_run_log, get_logger

from applications.pdd_publish.src.workflow import AutoRunOptions, _resolve_account_alias, auto_run
from applications.pdd_publish.src.feishu import PddFeishuError, write_publish_result
from applications.pdd_publish.src.pipeline import PublishError

from pdd.session.task_account import (
    _login_credentials_from_shop, _session_alias_exists, _task_session_account as _resolve_task_account,
)

JOB_NAME = "pdd_publish"

# 默认报告目录：与 pdd/.tmp 一致（已 gitignore），批量跑时不污染仓库根
DEFAULT_REPORT_DIR = Path("runtime/pdd/.tmp")


def _submit_flag(value):
    # Python 会把非空字符串 "false" 当成真值。提交开关严格按布尔语义处理。
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise PublishError("do_submit 必须是布尔值 true 或 false")


def _task_session_account(data, shop_info):
    """兼容旧入口的自定义别名解析器，筛选规则统一由平台会话模块实现。"""
    return _resolve_task_account(data, shop_info, resolve=_resolve_account_alias, exists=_session_alias_exists)


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """任务入口：一条 payload 发一个商品，返回带报告的结果。"""
    ensure_run_log(JOB_NAME)
    log = get_logger(JOB_NAME)

    data = dict(payload or {})
    # 在创建平台客户端前拒绝含糊的运行方式。多账号任务由调度中心分别派发。
    mode = data.get("mode", "once")
    if mode != "once" or data.get("accounts"):
        raise PublishError("渠道队列已下线，请通过设备调度执行单次上架")
    for key in ("update_feishu", "force_republish", "verify", "auto_login", "dry_run", "write_db"):
        if key in data and type(data[key]) is not bool:
            raise PublishError(f"{key} 必须是布尔值 true 或 false")
    if mode == "once" and not any(data.get(k) for k in (
            "task_params", "task_param", "channel_task", "record_id", "feishu_filter", "source_task_id", "legacy_source_id")):
        raise PublishError("单次上架缺少商品参数、record_id 或飞书筛选条件")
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

    # ── 入参三种形态（对齐抖店 applications/doudian_publish/main.py:151-190）──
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
        # publish_from_task_params——和抖店一样，应用层不碰飞书。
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

    # ① 记录 id：task_params 里可能带「记录id」（影刀表口径），取出来给回写和日志用。
    # 真正的飞书取数已经下沉到 publish_from_task_params（对齐抖店 auto 层），
    # 这里只做字段提取，不再自己调 load_task_params。
    if isinstance(task_params, dict) and task_params:
        record_id = record_id or str(
            task_params.get("记录id") or task_params.get("record_id") or ""
        )

    # 店铺与渠道由任务携带的目录资料决定（同抖店 applications/doudian_publish/main.py:209-214）。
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

    # ② 上架：**唯一实现是 ``applications.pdd_publish.src.workflow.auto_run``**
    # （2026-12-05 真机跑通后收敛：取数 / 类目四级下钻 / 规格值登记 /
    #   属性模板 / 运费模板 / 素材分流 / save / submit 全在那一层）。
    # 应用层只做 payload → AutoRunOptions 的翻译，不再自己拼 PublishOptions、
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
