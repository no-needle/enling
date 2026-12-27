"""抖店 CLI：完整浏览器登录 + Session 导入/保活 + 商品上架步骤。

用法
----
    python -m doudian login [--shop 店名] [--phone 手机号] [--sms-provider mysql|fnyunhao]
    python -m doudian session import-cookie --cookie "sessionid=..."
    python -m doudian session ensure-login --cdp http://127.0.0.1:9222
    python -m doudian session keepalive --cdp http://127.0.0.1:9222
    python -m doudian sms probe
    python -m doudian sms fetch --phone 19179655345 [--wait]
    python -m doudian product predict --image-url "https://..." \\
        --ms-token "..." --a-bogus "..." [--csrf-token "..."]
"""

from __future__ import annotations

# argparse：子命令。
import argparse

# json：打印业务响应。
import json

# os：读 DOUDIAN_SESSION_FILE。
import os

# sys：stderr / 退出码。
import sys

# Path：Session 路径。
from pathlib import Path

from common.envload import load_envs

from .browser.login import (
    BrowserLoginError,
    ensure_browser_login,
    keepalive_browser_session,
    sync_session_from_cdp_once,
)
from .client import DEFAULT_SESSION_PATH, DoudianClient
from .publish.category import resolve_category_by_names
from .publish.product import (
    ProductApiError,
    ProductPublisher,
    build_publish_model,
    goods_category_from_resolve,
)
from .session.import_cookies import (
    SessionImportError,
    format_cdp_setup_help,
    import_browser_session,
    import_cookie_header,
    import_cookies_any,
)


def _session_path() -> Path:
    """优先环境变量，否则包内默认文件。"""
    env = os.getenv("DOUDIAN_SESSION_FILE", "").strip()
    return Path(env) if env else DEFAULT_SESSION_PATH


def _mask_token(token: str | None) -> str:
    """日志脱敏：只打前后缀。"""
    if not token:
        return "(none)"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-6:]}"


def _print_session_import_ok(path: Path | str, payload: dict) -> None:
    n = len(payload.get("cookies") or [])
    print(
        f"imported {n} cookies → {path}; token={_mask_token(payload.get('token'))}"
    )
    print("可用 DoudianClient().load_session() 复用；勿提交 Session 文件。")


def _apply_risk_args(client: DoudianClient, args: argparse.Namespace) -> None:
    """把影刀传入的 CLI 风控参数写进 client。"""
    client.set_risk_params(
        ms_token=getattr(args, "ms_token", None),
        a_bogus=getattr(args, "a_bogus", None),
        fx_token=getattr(args, "fx_token", None),
        verify_fp=getattr(args, "verify_fp", None),
        csrf_token=getattr(args, "csrf_token", None),
    )


def _add_risk_arguments(parser: argparse.ArgumentParser) -> None:
    """商品子命令共用：影刀侧风控字段。"""
    parser.add_argument("--ms-token", default=None, help="影刀采集的 msToken")
    parser.add_argument("--a-bogus", default=None, help="影刀采集的 a_bogus")
    parser.add_argument("--fx-token", default=None, help="可选；不传则自动 /common/index/index")
    parser.add_argument("--verify-fp", default=None, help="可选；默认用 Cookie s_v_web_id")
    parser.add_argument(
        "--csrf-token",
        default=None,
        help="可选；对应请求头 x-secsdk-csrf-token",
    )


def _load_client(session_file: Path, args: argparse.Namespace) -> DoudianClient:
    client = DoudianClient()
    try:
        client.load_session(session_file)
    except (OSError, ValueError) as exc:
        raise SystemExit(
            f"load session failed: {exc}\n"
            "请先: python -m doudian session import-cookie --cookie '...'"
        ) from exc
    _apply_risk_args(client, args)
    return client


def cmd_session_import_cookie(args: argparse.Namespace, session_file: Path) -> int:
    try:
        # --cookie 可为头字符串；--from-json 为影刀 cookies JSON 文件
        if getattr(args, "from_json", None):
            path, payload = import_cookies_any(
                args.from_json,
                session_path=session_file,
            )
        else:
            path, payload = import_cookie_header(
                args.cookie,
                session_path=session_file,
            )
    except SessionImportError as exc:
        print(f"import-cookie failed: {exc}", file=sys.stderr)
        return 1
    _print_session_import_ok(path, payload)
    return 0


def cmd_session_import_browser(args: argparse.Namespace, session_file: Path) -> int:
    try:
        path, payload = import_browser_session(
            cdp_url=args.cdp,
            session_path=session_file,
        )
    except SessionImportError as exc:
        print(f"import-browser failed: {exc}", file=sys.stderr)
        print(format_cdp_setup_help(), file=sys.stderr)
        return 1
    _print_session_import_ok(path, payload)
    return 0


def cmd_session_show(session_file: Path) -> int:
    """打印 Session 是否存在及 Cookie 数量（不打印完整 token）。"""
    if not session_file.is_file():
        print(f"session missing: {session_file}", file=sys.stderr)
        return 1
    client = DoudianClient()
    try:
        client.load_session(session_file)
    except (OSError, ValueError) as exc:
        print(f"load session failed: {exc}", file=sys.stderr)
        return 1
    n = len(list(client.session.cookies))
    print(
        f"session={session_file} cookies={n} "
        f"token={_mask_token(client.token)} domain={client.domain}"
    )
    return 0


def _print_browser_login_ok(summary: dict) -> None:
    """打印 ensure-login / keepalive / sync-once / login 摘要（脱敏）。"""
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    path = summary.get("path")
    if path:
        print(f"Session 已同步 → {path}；勿提交 Session 文件。")


def cmd_login(args: argparse.Namespace, session_file: Path) -> int:
    """完整抖店登录：开自动化 Chrome → 短信/滑块/选店 → Session 落盘。

    对照影刀 process8 / process34/37/36。与 ``session ensure-login`` 不同：
    后者只**等待**已有 CDP 页出现 Cookie；本命令主动跑 ``ensure_login``。
    """
    # 接码通道：CLI 显式覆盖环境变量，避免改 ensure_login 公共签名
    provider = (getattr(args, "sms_provider", None) or "").strip()
    if provider:
        os.environ["DOUDIAN_SMS_PROVIDER"] = provider

    phone = (getattr(args, "phone", None) or "").strip() or None
    shop = (getattr(args, "shop", None) or "").strip() or None
    timeout = getattr(args, "timeout", None)
    # 默认允许按 DOUDIAN_CHROME_SYNC_PROFILE 做首次同步；显式 flag 同样为 True
    # （强制覆盖请设环境变量 DOUDIAN_CHROME_SYNC_PROFILE=1）
    do_sync = True
    if bool(getattr(args, "sync_from_daily", False)):
        os.environ["DOUDIAN_CHROME_SYNC_PROFILE"] = "1"
        do_sync = True

    from .browser.auth import ensure_login
    from .browser.runtime import DoudianPublishBrowser

    phone_hint = (
        f"***{phone[-4:]}" if phone and len(phone) >= 4 else (phone or "env")
    )
    print(
        "login: 打开自动化 Chrome → ensure_login"
        f" shop={shop or '-'} phone={phone_hint}"
        f" sms={os.getenv('DOUDIAN_SMS_PROVIDER') or 'mysql'}"
        f" session={session_file}"
    )
    browser = DoudianPublishBrowser(sync_from_daily=do_sync)
    summary: dict | None = None
    try:
        browser.open()
        summary = ensure_login(
            browser,
            shop=shop,
            phone=phone,
            timeout_sec=float(timeout) if timeout is not None else None,
            navigate=not bool(getattr(args, "no_navigate", False)),
            session_path=session_file,
        )
    except BrowserLoginError as exc:
        print(f"login failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI 统一出口
        print(f"login error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        # 默认保持窗口：登录态写在 automation profile；--close 才关
        if bool(getattr(args, "close", False)):
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass

    if not summary:
        return 1

    # 脱敏摘要：不把整段 token / 完整验证码打到 stdout
    pl = summary.get("phone_login") or {}
    ash = pl.get("account_shop") if isinstance(pl.get("account_shop"), dict) else {}
    safe = {
        "ok": summary.get("ok"),
        "branch": summary.get("branch"),
        "final_url": (summary.get("final_url") or "")[:160],
        "cookie_count": summary.get("cookie_count"),
        "token_present": summary.get("token_present"),
        "phone_login": {
            "attempted": pl.get("attempted"),
            "skipped": pl.get("skipped"),
            "reason": pl.get("reason"),
            "sms_provider": pl.get("sms_provider"),
            "sent_code": pl.get("sent_code"),
            "code_filled": pl.get("code_filled"),
            "clicked_login": pl.get("clicked_login"),
            "sent_at": pl.get("sent_at"),
            "account_shop": ash.get("mode") if ash else None,
            "error": (pl.get("error") or "")[:200] or None,
        },
        "shop_switch": summary.get("shop_switch"),
        "path": str(session_file),
    }
    _print_browser_login_ok(safe)
    return 0 if summary.get("ok") else 1


def cmd_session_ensure_login(args: argparse.Namespace, session_file: Path) -> int:
    """等待真实浏览器出现 sessionid，再写入 Session（对照影刀 process8 结果态）。"""
    try:
        summary = ensure_browser_login(
            cdp_url=args.cdp,
            session_path=session_file,
            home_url=args.home_url,
            timeout_sec=args.timeout,
            poll_sec=args.poll,
            navigate=not args.no_navigate,
        )
    except BrowserLoginError as exc:
        print(f"ensure-login failed: {exc}", file=sys.stderr)
        return 1
    _print_browser_login_ok(summary)
    return 0


def cmd_session_keepalive(args: argparse.Namespace, session_file: Path) -> int:
    """刷新商家页并同步 Cookie；可选探活 ``__token``。"""
    try:
        summary = keepalive_browser_session(
            cdp_url=args.cdp,
            session_path=session_file,
            home_url=args.home_url,
            refresh_fx_token=not args.skip_fx_token,
        )
    except BrowserLoginError as exc:
        print(f"keepalive failed: {exc}", file=sys.stderr)
        return 1
    _print_browser_login_ok(summary)
    if summary.get("fx_token_ok") is False:
        print(
            f"警告: Cookie 已同步，但 __token 探活失败: {summary.get('fx_token_error')}",
            file=sys.stderr,
        )
    return 0


def cmd_session_sync_once(args: argparse.Namespace, session_file: Path) -> int:
    """只拉一次 CDP Cookie 落盘（影刀登完立刻同步，不导航）。"""
    try:
        summary = sync_session_from_cdp_once(
            cdp_url=args.cdp,
            session_path=session_file,
        )
    except BrowserLoginError as exc:
        print(f"sync-once failed: {exc}", file=sys.stderr)
        return 1
    _print_browser_login_ok(summary)
    return 0


def cmd_product_predict(args: argparse.Namespace, session_file: Path) -> int:
    """上架流程：submitPredictTask（需影刀 msToken/a_bogus）。"""
    client = _load_client(session_file, args)
    pub = ProductPublisher(client)
    files = [{"type": args.image_type, "url": args.image_url}]
    try:
        body = pub.submit_predict_task(
            files=files,
            publish_id=args.publish_id,
            shop_id=args.shop_id,
            scene=args.scene,
        )
    except (ProductApiError, ValueError) as exc:
        print(f"predict failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(body, ensure_ascii=False, indent=2))
    return 0


def cmd_product_resolve_category(args: argparse.Namespace, session_file: Path) -> int:
    """一二三级中文名 → 叶子 category_id。"""
    client = _load_client(session_file, args)
    try:
        got = resolve_category_by_names(
            client,
            args.level1,
            args.level2,
            args.level3,
            args.level4,
        )
    except (ProductApiError, ValueError) as exc:
        print(f"resolve-category failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(got, ensure_ascii=False, indent=2))
    return 0


def cmd_product_freight(args: argparse.Namespace, session_file: Path) -> int:
    """从已有商品 previewDetail 解析运费模板 ID（无需 a_bogus）。"""
    client = _load_client(session_file, args)
    pub = ProductPublisher(client)
    try:
        fid = pub.resolve_freight_id(
            args.freight_id,
            from_product_id=args.product_id,
        )
        detail = None
        if args.product_id:
            detail = pub.preview_detail(args.product_id)
        elif args.with_name:
            # 再拉一次列表首条详情拿名称
            listed = pub.list_products(page=1, page_size=1)
            rows = listed.get("data") or []
            if rows:
                detail = pub.preview_detail(rows[0]["product_id"])
    except (ProductApiError, ValueError) as exc:
        print(f"freight failed: {exc}", file=sys.stderr)
        return 1
    payload: dict = {"freight_id": fid}
    if isinstance(detail, dict):
        data = detail.get("data") or {}
        payload["freight_name"] = data.get("freight_name")
        payload["from_product_id"] = data.get("product_id")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_product_batch_upload(args: argparse.Namespace, session_file: Path) -> int:
    """发布页 ``/product/img/batchupload``（需影刀风控参数）。"""
    client = _load_client(session_file, args)
    pub = ProductPublisher(client)
    try:
        body = pub.batch_upload_images(list(args.file))
    except (ProductApiError, ValueError, FileNotFoundError, OSError) as exc:
        print(f"batch-upload failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(body, ensure_ascii=False, indent=2))
    return 0


def cmd_product_publish(args: argparse.Namespace, session_file: Path) -> int:
    """完整上架流水线（需 Session + 风控；schema/提交建议影刀页内现签）。"""
    from .publish_pipeline import publish_product

    product_path = Path(args.product_json)
    if not product_path.is_file():
        print(f"product json missing: {product_path}", file=sys.stderr)
        return 1
    try:
        product = json.loads(product_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"read product json failed: {exc}", file=sys.stderr)
        return 1
    if not isinstance(product, dict):
        print("product json 必须是对象", file=sys.stderr)
        return 1

    client = _load_client(session_file, args)
    report = publish_product(
        product,
        client=client,
        asset_dir=args.asset_dir,
        do_submit=not args.dry_run,
        include_sku_pic=bool(args.include_sku_pic),
        report_dir=args.report_dir,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not report.get("block") else 2


def cmd_product_build_model(args: argparse.Namespace, session_file: Path) -> int:
    """本地拼最小 schema.model（不提交；可先看结构）。"""
    client = _load_client(session_file, args)
    pub = ProductPublisher(client)
    try:
        resolved = resolve_category_by_names(
            client,
            args.level1,
            args.level2,
            args.level3,
            args.level4,
        )
        gc = goods_category_from_resolve(resolved)
        freight_id = pub.resolve_freight_id(
            args.freight_id,
            from_product_id=args.product_id,
        )
        model = build_publish_model(
            goods_category=gc,
            title=args.title,
            pic_urls=list(args.pic_url),
            price=args.price,
            stock=args.stock,
            freight_id=freight_id,
            market_price=args.market_price,
        )
    except (ProductApiError, ValueError) as exc:
        print(f"build-model failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"model": model, "category": resolved}, ensure_ascii=False, indent=2))
    return 0


def cmd_sms_probe(args: argparse.Namespace) -> int:
    """探测 MySQL 接码表是否可连（对照影刀 process37）。"""
    from .browser.sms_code import SmsCodeError, probe_sms_db

    try:
        summary = probe_sms_db(table=args.table)
    except SmsCodeError as exc:
        print(f"sms probe failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_sms_fetch(args: argparse.Namespace) -> int:
    """查 ``sms_verification_code`` 抽出验证码；默认只查一次，``--wait`` 才轮询。"""
    from .browser.sms_code import (
        SmsCodeError,
        extract_sms_code,
        fetch_latest_sms_row,
        wait_sms_code,
    )

    phone = (args.phone or os.getenv("DOUDIAN_LOGIN_PHONE") or "").strip()
    if not phone:
        print(
            "请传 --phone 或在 doudian/.env 设置 DOUDIAN_LOGIN_PHONE",
            file=sys.stderr,
        )
        return 1
    lookback = float(args.lookback)
    try:
        if args.wait:
            code = wait_sms_code(
                phone,
                attempts=int(args.attempts),
                interval_sec=float(args.interval),
                lookback_minutes=lookback,
                table=args.table,
            )
            row = None
        else:
            row = fetch_latest_sms_row(
                phone, lookback_minutes=lookback, table=args.table
            )
            code = extract_sms_code(str((row or {}).get("content") or ""))
    except SmsCodeError as exc:
        print(f"sms fetch failed: {exc}", file=sys.stderr)
        return 1

    masked = f"***{phone[-4:]}" if len(phone) >= 4 else "***"
    out: dict = {
        "phone": masked,
        "lookback_minutes": lookback,
        "code": code or "",
        "found": bool(code),
    }
    if row is not None:
        out["row_id"] = row.get("id")
        out["created_at"] = str(row.get("created_at") or "")
        content = str(row.get("content") or "")
        # 正文可能含完整验证码：只打长度，避免日志泄漏
        out["content_len"] = len(content)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if code else 2


def cmd_publish_auto(args: argparse.Namespace) -> int:
    """无影刀上架：转调 apps.doudian_publish（库编排仍在 doudian.publish.auto）。"""
    # 任务入口统一在 apps/，便于后期调度器按名启动；本子命令保留兼容。
    from apps.doudian_publish import main as apps_doudian_publish_main

    argv: list[str] = []
    if args.record_id:
        argv.extend(["--record-id", args.record_id])
    if args.cdp:
        argv.extend(["--cdp", args.cdp])
    if args.asset_dir:
        argv.extend(["--asset-dir", args.asset_dir])
    if args.channel:
        argv.extend(["--channel", args.channel])
    if args.shop:
        argv.extend(["--shop", args.shop])
    if args.consumer:
        argv.extend(["--consumer", args.consumer])
    argv.extend(["--wait", str(args.wait)])
    argv.extend(["--max-tasks", str(args.max_tasks)])
    if args.dry_run:
        argv.append("--dry-run")
    if args.enable_spec_code:
        argv.append("--enable-spec-code")
    if args.skip_spec_db:
        argv.append("--skip-spec-db")
    return apps_doudian_publish_main(argv)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m doudian",
        description="抖店：Cookie Session + 无影刀上架编排 / 商品步骤",
    )
    parser.add_argument(
        "--session",
        default=None,
        help=f"Session 文件路径（默认 {_session_path()}）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    login_p = sub.add_parser(
        "login",
        help="完整登录：自动化 Chrome + 短信/滑块/选店 + Session 落盘",
    )
    login_p.add_argument(
        "--shop",
        default=None,
        help="目标店铺名（填码后选店 / 主页切店）；默认 DOUDIAN_PUBLISH_SHOP",
    )
    login_p.add_argument(
        "--phone",
        default=None,
        help="登录手机号；默认 DOUDIAN_LOGIN_PHONE",
    )
    login_p.add_argument(
        "--sms-provider",
        default=None,
        choices=("mysql", "fnyunhao"),
        help="接码来源；默认 DOUDIAN_SMS_PROVIDER 或 mysql",
    )
    login_p.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="等待登录秒数；默认 DOUDIAN_LOGIN_TIMEOUT_SEC 或 600",
    )
    login_p.add_argument(
        "--sync-from-daily",
        action="store_true",
        help="启动前强制从日常 Chrome Default 同步 profile（会冲掉已登录态）",
    )
    login_p.add_argument(
        "--no-navigate",
        action="store_true",
        help="不主动打开商家首页，只在当前页判定/登录",
    )
    login_p.add_argument(
        "--close",
        action="store_true",
        help="结束后关闭自动化 Chrome（默认保持窗口以便复用 Cookie）",
    )

    session_p = sub.add_parser("session", help="Session 导入 / 查看")
    session_sub = session_p.add_subparsers(dest="session_command", required=True)

    import_cookie_p = session_sub.add_parser(
        "import-cookie",
        help="从 Cookie 头或影刀 cookies JSON 导入",
    )
    import_cookie_p.add_argument(
        "--cookie",
        default=None,
        help='Cookie 头，如 "sessionid=...; ttwid=..."',
    )
    import_cookie_p.add_argument(
        "--from-json",
        default=None,
        help="影刀 get_cookies / 保存 Cookie 的 JSON 文件路径（含 HttpOnly sessionid）",
    )

    import_browser_p = session_sub.add_parser(
        "import-browser",
        help="CDP 附着导入（可选）",
    )
    import_browser_p.add_argument(
        "--cdp",
        default=None,
        help="默认环境变量 DOUDIAN_CHROME_CDP",
    )
    session_sub.add_parser("show", help="查看本地 Session 摘要（脱敏）")

    ensure_p = session_sub.add_parser(
        "ensure-login",
        help="等待真实浏览器登录完成并同步 Session（对照影刀 process8）",
    )
    ensure_p.add_argument(
        "--cdp",
        default=None,
        help="默认环境变量 DOUDIAN_CHROME_CDP",
    )
    ensure_p.add_argument(
        "--home-url",
        default="https://fxg.jinritemai.com/ffa/mshop/homepage/index",
        help="可选导航目标；默认商家后台首页",
    )
    ensure_p.add_argument(
        "--timeout",
        type=float,
        default=180,
        help="等待登录秒数，默认 180",
    )
    ensure_p.add_argument(
        "--poll",
        type=float,
        default=3,
        help="轮询间隔秒，默认 3",
    )
    ensure_p.add_argument(
        "--no-navigate",
        action="store_true",
        help="不主动导航，只轮询当前标签 Cookie/URL",
    )

    keepalive_p = session_sub.add_parser(
        "keepalive",
        help="刷新商家页并同步 Session（浏览器真源保活）",
    )
    keepalive_p.add_argument(
        "--cdp",
        default=None,
        help="默认环境变量 DOUDIAN_CHROME_CDP",
    )
    keepalive_p.add_argument(
        "--home-url",
        default="https://fxg.jinritemai.com/ffa/mshop/homepage/index",
        help="刷新/打开的商家页 URL",
    )
    keepalive_p.add_argument(
        "--skip-fx-token",
        action="store_true",
        help="不同步后探活 /common/index/index 的 __token",
    )

    sync_once_p = session_sub.add_parser(
        "sync-once",
        help="只拉一次 CDP Cookie 落盘（不导航；影刀登完立刻同步）",
    )
    sync_once_p.add_argument(
        "--cdp",
        default=None,
        help="默认环境变量 DOUDIAN_CHROME_CDP",
    )

    product_p = sub.add_parser("product", help="商品上架步骤")
    product_sub = product_p.add_subparsers(dest="product_command", required=True)
    predict_p = product_sub.add_parser(
        "predict",
        help="submitPredictTask（主图预测；需影刀风控参数）",
    )
    predict_p.add_argument("--image-url", required=True, help="已上传素材的 CDN URL")
    predict_p.add_argument("--image-type", default="jpg", help="素材类型，默认 jpg")
    predict_p.add_argument("--publish-id", default=None, help="不传则 shop_id+时间戳")
    predict_p.add_argument("--shop-id", default=None, help="覆盖 Cookie 中的店铺 ID")
    predict_p.add_argument("--scene", type=int, default=5, help="抓包默认 5")
    _add_risk_arguments(predict_p)

    resolve_p = product_sub.add_parser(
        "resolve-category",
        help="一二三级类目中文名 → 叶子 category_id",
    )
    resolve_p.add_argument("--level1", required=True, help="一级类目名，如 服装")
    resolve_p.add_argument("--level2", required=True, help="二级类目名，如 女装")
    resolve_p.add_argument("--level3", required=True, help="三级类目名，如 连衣裙")
    resolve_p.add_argument("--level4", default=None, help="可选四级（非叶子三级时）")
    _add_risk_arguments(resolve_p)

    upload_p = product_sub.add_parser(
        "batch-upload",
        help="发布页批量传图 /product/img/batchupload（需影刀风控）",
    )
    upload_p.add_argument(
        "--file",
        action="append",
        required=True,
        help="本地图片路径，可重复传入多张 → image[0], image[1]…",
    )
    _add_risk_arguments(upload_p)

    freight_p = product_sub.add_parser(
        "freight",
        help="解析运费模板 ID（previewDetail 回退；无需 a_bogus）",
    )
    freight_p.add_argument("--freight-id", default=None, help="显式指定则直接返回")
    freight_p.add_argument(
        "--product-id",
        default=None,
        help="从该商品 previewDetail 读 freight_id",
    )
    freight_p.add_argument(
        "--with-name",
        action="store_true",
        help="顺带打印 freight_name（会多一次 previewDetail）",
    )
    _add_risk_arguments(freight_p)

    publish_p = product_sub.add_parser(
        "publish",
        help="完整上架流水线（product JSON + 素材目录；需风控签）",
    )
    publish_p.add_argument(
        "--product-json",
        required=True,
        help="商品字典 JSON（飞书当前商品或精简 PRODUCT）",
    )
    publish_p.add_argument(
        "--asset-dir",
        required=True,
        help="素材根目录（含电脑端主图-其他素材 等子目录）",
    )
    publish_p.add_argument(
        "--report-dir",
        default=None,
        help="报告落盘目录；默认素材父目录",
    )
    publish_p.add_argument(
        "--dry-run",
        action="store_true",
        help="只拼 model，不调 addWithSchema",
    )
    publish_p.add_argument(
        "--include-sku-pic",
        action="store_true",
        help="写入 sku_pic（部分类目会 10013，默认不写）",
    )
    _add_risk_arguments(publish_p)

    model_p = product_sub.add_parser(
        "build-model",
        help="拼最小 schema.model（不提交；类目+图+价+运费）",
    )
    model_p.add_argument("--level1", required=True)
    model_p.add_argument("--level2", required=True)
    model_p.add_argument("--level3", required=True)
    model_p.add_argument("--level4", default=None)
    model_p.add_argument("--title", required=True, help="商品标题")
    model_p.add_argument(
        "--pic-url",
        action="append",
        required=True,
        help="主图 CDN URL，可重复传入多张",
    )
    model_p.add_argument("--price", required=True, help="SKU 价（元字符串，如 99.00）")
    model_p.add_argument("--stock", type=int, required=True, help="库存")
    model_p.add_argument("--market-price", default=None, help="市场价；默认=price")
    model_p.add_argument("--freight-id", default=None, help="不传则从店铺已有商品回退")
    model_p.add_argument("--product-id", default=None, help="指定抄运费的商品")
    _add_risk_arguments(model_p)

    mode_p = sub.add_parser("publish-mode", help="管理指定店铺的上架渠道")
    mode_p.add_argument("action", choices=("status", "downgrade", "reset"),
                        help="status 查询，downgrade 手动降级为网页提交，reset 恢复 API 优先")
    mode_p.add_argument("--shop", required=True, help="与上架任务完全一致的店铺全名")

    recovery = sub.add_parser("publish-receipt", help="仅在原任务结束且人工核对后台之后处理网页占位")
    recovery.add_argument("--shop", required=True)
    recovery.add_argument("--record-id", required=True, help="飞书记录 ID")
    decision = recovery.add_mutually_exclusive_group(required=True)
    decision.add_argument("--product-id", help="已核对的商品 ID，重跑时只复查")
    decision.add_argument("--confirm-not-created", action="store_true", help="确认未创建商品，允许重试")

    auto_p = sub.add_parser(
        "publish-auto",
        help="无影刀上架：飞书读参 + 下素材 + CDP 采签 + 提交",
    )
    auto_p.add_argument(
        "--record-id",
        default=None,
        help="指定飞书上架商品表 record_id；不传则走恩零取任务循环",
    )
    auto_p.add_argument(
        "--cdp",
        default=None,
        help="默认环境变量 DOUDIAN_CHROME_CDP",
    )
    auto_p.add_argument(
        "--asset-dir",
        default=None,
        help="素材工作目录；默认 DOUDIAN_ASSET_DIR 或桌面/上架文件夹",
    )
    auto_p.add_argument("--channel", default=None, help="任务渠道，默认抖音")
    auto_p.add_argument("--shop", default=None, help="店铺名；默认 DOUDIAN_PUBLISH_SHOP")
    auto_p.add_argument(
        "--consumer",
        default=None,
        help="消费者名；默认 DOUDIAN_PUBLISH_CONSUMER",
    )
    auto_p.add_argument(
        "--wait",
        type=float,
        default=5,
        help="取任务长轮询秒数",
    )
    auto_p.add_argument(
        "--max-tasks",
        type=int,
        default=0,
        help="最多处理条数；0=直到队列空",
    )
    auto_p.add_argument(
        "--dry-run",
        action="store_true",
        help="不提交 addWithSchema",
    )
    auto_p.add_argument(
        "--enable-spec-code",
        action="store_true",
        help="规格参数1 追加随机编号",
    )
    auto_p.add_argument(
        "--skip-spec-db",
        action="store_true",
        help="不读 MySQL 上架规格信息表",
    )

    sms_p = sub.add_parser(
        "sms",
        help="短信接码表（对照影刀 process37 / sms_verification_code）",
    )
    sms_sub = sms_p.add_subparsers(dest="sms_command", required=True)
    sms_probe_p = sms_sub.add_parser("probe", help="探测 MySQL 与接码表结构")
    sms_probe_p.add_argument(
        "--table",
        default=None,
        help="默认 sms_verification_code / DOUDIAN_SMS_TABLE",
    )
    sms_fetch_p = sms_sub.add_parser(
        "fetch",
        help="按手机号查最新短信并抽取验证码",
    )
    sms_fetch_p.add_argument(
        "--phone",
        default=None,
        help="默认 DOUDIAN_LOGIN_PHONE",
    )
    sms_fetch_p.add_argument(
        "--lookback",
        type=float,
        default=2.0,
        help="回看分钟数，默认 2（对齐影刀）；调通时可加大如 1440",
    )
    sms_fetch_p.add_argument(
        "--table",
        default=None,
        help="默认 sms_verification_code",
    )
    sms_fetch_p.add_argument(
        "--wait",
        action="store_true",
        help="轮询等待新短信（默认只查一次）",
    )
    sms_fetch_p.add_argument(
        "--attempts",
        type=int,
        default=10,
        help="--wait 时最大轮询次数",
    )
    sms_fetch_p.add_argument(
        "--interval",
        type=float,
        default=6.0,
        help="--wait 时间隔秒",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    # 根 .env（公共）+ doudian/.env（业务）
    load_envs("doudian")
    parser = build_parser()
    args = parser.parse_args(argv)
    session_file = Path(args.session) if args.session else _session_path()

    if args.command == "publish-receipt":
        from .publish import auto  # 只处理同店同记录的未知回执，不触发发布请求。

        if not args.shop.strip() or not args.record_id.strip():
            parser.error("请填写店铺全名和飞书记录 ID")
        try:
            auto._recover_browser_receipt(args.shop.strip(), args.record_id.strip(), args.product_id)
        except auto.AutoPublishError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except (auto.DbError, auto.FeishuLoadError, OSError) as exc:
            print(f"处理回执失败（{type(exc).__name__}），请核对本机和飞书状态", file=sys.stderr)
            return 1
        print("已登记商品编号，重跑原任务只复查" if args.product_id else "已确认未创建，可重试原任务")
        return 0

    if args.command == "publish-mode":
        from .publish import auto  # 使用与调度任务相同的店名规则和本机存储。

        shop = args.shop.strip()
        if not shop:
            parser.error("请填写店铺全名")
        # 手动和自动降级共用同一份店铺标记，重复设置不会反转状态，也不触碰商品回执。
        try:
            if args.action in ("downgrade", "reset"):
                auto._set_browser_mode(shop, args.action == "downgrade")
            selected = auto._browser_mode(shop)
            mode = "应用降级已关闭" if selected is None else ("网页提交（已降级）" if selected else "API 优先")
        except auto.AutoPublishError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        scope = "网关共享" if auto._mode_client() else "本机"
        print(f"{shop} · {scope}后续任务 · {mode}")
        return 0

    if args.command == "login":
        return cmd_login(args, session_file)
    if args.command == "session":
        if args.session_command == "import-cookie":
            if not args.cookie and not args.from_json:
                parser.error("import-cookie 需要 --cookie 或 --from-json")
            return cmd_session_import_cookie(args, session_file)
        if args.session_command == "import-browser":
            return cmd_session_import_browser(args, session_file)
        if args.session_command == "show":
            return cmd_session_show(session_file)
        if args.session_command == "ensure-login":
            return cmd_session_ensure_login(args, session_file)
        if args.session_command == "keepalive":
            return cmd_session_keepalive(args, session_file)
        if args.session_command == "sync-once":
            return cmd_session_sync_once(args, session_file)
    if args.command == "product":
        if args.product_command == "predict":
            return cmd_product_predict(args, session_file)
        if args.product_command == "resolve-category":
            return cmd_product_resolve_category(args, session_file)
        if args.product_command == "batch-upload":
            return cmd_product_batch_upload(args, session_file)
        if args.product_command == "freight":
            return cmd_product_freight(args, session_file)
        if args.product_command == "publish":
            return cmd_product_publish(args, session_file)
        if args.product_command == "build-model":
            return cmd_product_build_model(args, session_file)
    if args.command == "publish-auto":
        return cmd_publish_auto(args)
    if args.command == "sms":
        if args.sms_command == "probe":
            return cmd_sms_probe(args)
        if args.sms_command == "fetch":
            return cmd_sms_fetch(args)
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
