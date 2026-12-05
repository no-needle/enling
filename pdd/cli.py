"""拼多多 CLI：登录 / Session / 通用接口排查 / 图片 / 素材 / 上架。

用法
----
    # 0) 登录（会话探针 → 必要时开浏览器登录 → Cookie 落盘）
    python -m pdd login
    python -m pdd login --force --phone 13xxxxxxxxx      # 强制重登
    python -m pdd login --cookie "PASS_ID=..."           # 只导入 Cookie

    # 1) 从 DevTools 复制 Cookie 头导入
    python -m pdd session import-cookie --cookie "PASS_ID=...; SUB_PASS_ID=...; JSESSIONID=..."

    # 2) 或从已登录的调试 Chrome 直接拉（先启动带 --remote-debugging-port=9222 的 Chrome）
    python -m pdd session import-browser

    # 3) 看本地 Session 摘要（token 已脱敏）
    python -m pdd session show

    # 3.5) 手动刷新登录态：按飞书店铺名探测/恢复，必要时开浏览器人工登录
    python -m pdd session refresh --list-shops        # 先看能刷哪些店
    python -m pdd session refresh --shop 哇爱旗舰店    # 刷一个店
    python -m pdd session refresh --all               # 刷索引里全部已绑定店铺
    python -m pdd session refresh --shop 哇爱旗舰店 --force   # 本地看着有效也强制重采

    # 4) 打任意接口做抓包验证：路径 / 参数照抄 Network 面板
    python -m pdd api get  --path /API_PATH --param page=1 --param size=20
    python -m pdd api post --path /API_PATH --json '{"a":1}' --out pdd/.out/api.json

    # 5) 一条命令跑完整上架（登录 → 传图 → 建壳 → 保存 → 提交 → 校验）
    python -m pdd publish run --task-params-file task.json --dry-run
    python -m pdd publish run --task-params-file task.json

    # 6) 上架后单独校验线上状态
    python -m pdd goods verify --goods-id 1034788762015

设计说明
--------
CLI 只做「登录态管理 + 通用调试 + 业务入口」，具体协议都封在子模块里：
``pdd.login``（登录）、``pdd.galerie``（图片）、``pdd.publish.*``（上架）、
``pdd.goods``（校验）。这样同事排查时能直接 ``python -m pdd api ...`` 对照抓包。

标准库 / 第三方依赖
------------------
"""

from __future__ import annotations

# argparse：子命令解析（与仓库其他业务包保持同一套写法）。
import argparse

# json：输出响应 / 解析 ``--json`` / 读 task_params 文件。
import json

# os：读 ``PDD_SESSION_FILE`` 覆盖默认 Session 路径。
import os

# sys：错误走 stderr，退出码交给 SystemExit。
import sys

# Path：Session / 输出文件路径。
from pathlib import Path

from .anti_content import AntiContentMissing, parse_devtools
from .client import (
    DEFAULT_SESSION_PATH,
    PddApiError,
    PddClient,
    PddSessionExpiredError,
)
from .galerie import DEFAULT_BUCKET_TAG, GalerieError, PddGalerie
from .goods import verify_published
from .login import PddLoginError, ensure_login, login_with_cookie, probe_session
from .material import DEFAULT_MATERIAL_TYPE, MaterialError, get_goods_material
from .publish.commit import (
    CommitError,
    create_goods,
    GalleryImage,
    GoodsCommit,
    GoodsDraft,
    Sku,
    build_body,
    yuan_to_cents,
)
from .publish.pipeline import PublishError, PublishOptions, publish_from_task_params
from .session.import_cookies import (
    SessionImportError,
    format_cdp_setup_help,
    import_browser_session,
    import_cookie_header,
)


def _account(args: argparse.Namespace) -> str | None:
    """从全局 ``--account`` 取会话别名（多账号）；没给返回 None。"""
    return (getattr(args, "session_account", None) or "").strip() or None


def _session_path(account: str | None = None) -> Path:
    """Session 路径优先级：账号别名 > ``--session`` > ``PDD_SESSION_FILE`` > 包内默认。

    给了 ``--account 哇爱-旗舰店`` 就指向 ``pdd/.pdd_sessions/哇爱-旗舰店.json``，
    两个店铺各写各的文件，互不覆盖——这是多账号不串号的根。
    """
    if account:
        from .session.store import AccountStore

        return AccountStore().path_for(account)
    env = (os.getenv("PDD_SESSION_FILE") or "").strip()
    return Path(env) if env else DEFAULT_SESSION_PATH



def _mask_token(token: str | None) -> str:
    """脱敏：只留前后各 6 位，避免完整 JWT/长串进日志与终端历史。"""
    if not token:
        return "(none)"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-6:]}"


def _print_import_ok(path: Path | str, payload: dict) -> None:
    n = len(payload.get("cookies") or [])
    print(f"imported {n} cookies → {path}; token={_mask_token(payload.get('token'))}")
    print("可用 PddClient().load_session() 复用；Session 文件已 gitignore，勿提交。")


def _load_client(
    session_file: Path,
    anti_content: str | None = None,
    account: str | None = None,
) -> PddClient:
    """加载 Session 构造客户端；失败时提示下一步命令并退出码 1。

    传了 ``account`` 时客户端会绑定该账号文件，并在每次请求后把变化的
    Cookie 自动写回——这是「Cookie 实时保存更新」在 CLI 侧的入口。
    """
    client = PddClient(account=account, session_path=session_file)
    try:
        client.load_session(session_file)
    except (OSError, ValueError, FileNotFoundError) as exc:
        print(f"load session failed: {exc}", file=sys.stderr)
        hint = f" --account {account}" if account else ""
        print(
            f"请先: python -m pdd session import-cookie{hint} --cookie '...'",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    if anti_content:
        # anti-content 由前端 JS 生成，这里允许手工粘贴抓包值做一次性验证。
        client.set_anti_content(anti_content)
    return client



def cmd_session_import_cookie(args: argparse.Namespace, session_file: Path) -> int:
    """导入 Cookie 头。带 ``--account`` 时写进多账号仓库并刷新索引。"""
    account = _account(args)
    if account:
        from .session.store import AccountStore

        store = AccountStore()
        try:
            meta = store.import_cookie_header(
                account,
                args.cookie,
                shop_name=args.shop or "",
                mall_id=args.mall or "",
                cdp_url=args.cdp or "",
            )
        except (SessionImportError, ValueError) as exc:
            print(f"import-cookie failed: {exc}", file=sys.stderr)
            return 1
        print(
            f"imported {meta.cookie_count} cookies → {meta.session_file}\n"
            f"account={meta.alias} token={meta.token or '(none)'} status={meta.status}"
        )
        if args.set_default:
            store.set_default(meta.alias)
            print(f"默认账号已设为: {meta.alias}")
        return 0

    try:
        path, payload = import_cookie_header(args.cookie, session_path=session_file)
    except SessionImportError as exc:
        print(f"import-cookie failed: {exc}", file=sys.stderr)
        return 1
    _print_import_ok(path, payload)
    return 0


def cmd_session_import_browser(args: argparse.Namespace, session_file: Path) -> int:
    """CDP 导入。带 ``--account`` 时落到该账号文件（并合并旧 Cookie）。"""
    account = _account(args)
    if account:
        from .session.store import AccountStore
        from .session.watcher import CookieWatcher, WatchTarget

        store = AccountStore()
        target = WatchTarget(alias=account, cdp_url=args.cdp or "")
        result = CookieWatcher([target], store=store).sync_one(target)
        if not result.get("ok"):
            print(f"import-browser failed: {result.get('reason')}", file=sys.stderr)
            print(format_cdp_setup_help(), file=sys.stderr)
            return 1
        meta = store.get(account)
        print(
            f"imported {meta.cookie_count if meta else 0} cookies → "
            f"{meta.session_file if meta else target.alias}"
        )
        return 0

    try:
        path, payload = import_browser_session(cdp_url=args.cdp, session_path=session_file)
    except SessionImportError as exc:
        print(f"import-browser failed: {exc}", file=sys.stderr)
        print(format_cdp_setup_help(), file=sys.stderr)
        return 1
    _print_import_ok(path, payload)
    return 0


def cmd_session_show(args: argparse.Namespace, session_file: Path) -> int:
    """查看某个 Session 摘要（token 已脱敏）。"""
    if not session_file.is_file():
        print(f"session missing: {session_file}", file=sys.stderr)
        return 1
    client = PddClient(account=_account(args), session_path=session_file)
    try:
        client.load_session(session_file)
    except (OSError, ValueError) as exc:
        print(f"load session failed: {exc}", file=sys.stderr)
        return 1
    n = len(list(client.session.cookies))
    account = _account(args)
    prefix = f"account={account} " if account else ""
    print(
        f"{prefix}session={session_file} cookies={n} "
        f"token={_mask_token(client.token)} domain={client.domain}"
    )
    return 0


def cmd_session_clear(args: argparse.Namespace, session_file: Path) -> int:
    """删除本地 Session：换账号 / Cookie 彻底失效时用。"""
    account = _account(args)
    if account:
        from .session.store import AccountStore

        removed = AccountStore().remove(account)
        print(f"{'cleared' if removed else 'no session'}: {session_file}")
        return 0
    PddClient().clear_session(session_file)
    print(f"cleared: {session_file}")
    return 0


def cmd_session_list(args: argparse.Namespace) -> int:
    """列出所有账号（脱敏摘要）：状态 / Cookie 数 / 最后刷新时间 / CDP。"""
    from .session.store import AccountStore

    store = AccountStore()
    metas = store.list_accounts()
    default = store.default_alias()
    print(f"会话目录: {store.root}")
    if not metas:
        print("（还没有任何账号）先导入：")
        print("  python -m pdd session import-cookie --account 哇爱-旗舰店 --cookie 'PASS_ID=...'")
        return 0
    for meta in metas:
        flag = " *" if meta.alias == default else ""
        print(
            f"- {meta.alias}{flag}\n"
            f"    文件    : {meta.session_file}\n"
            f"    店铺    : {meta.shop_name or '-'}   mall_id={meta.mall_id or '-'}\n"
            f"    状态    : {meta.status}  cookies={meta.cookie_count}  "
            f"rev={meta.revision}\n"
            f"    token   : {meta.token or '(none)'}\n"
            f"    更新    : {meta.updated_at or '-'}   探活: {meta.checked_at or '-'}\n"
            f"    CDP     : {meta.cdp_url or '-'}"
        )
        if meta.last_error:
            print(f"    最近错误: {meta.last_error}")
    if not args.full:
        print("\n（--full 打印 Cookie 名字清单）")
    else:
        for meta in metas:
            print(f"[{meta.alias}] " + ", ".join(meta.cookie_names or ["(空)"]))
    return 0


def cmd_session_default(args: argparse.Namespace) -> int:
    """设置默认账号（不写 --account 时用它）。"""
    from .session.store import AccountStore

    account = _account(args)
    if not account:
        print("需要 --account 指定要设为默认的账号", file=sys.stderr)
        return 2
    store = AccountStore()
    try:
        meta = store.set_default(account)
    except (FileNotFoundError, ValueError) as exc:
        print(f"设置失败: {exc}", file=sys.stderr)
        return 1
    print(f"默认账号 = {meta.alias} ({meta.session_file})")
    return 0


def cmd_session_launch_chrome(args: argparse.Namespace) -> int:
    """给某个账号单独拉一个带调试端口的 Chrome（多账号 = 多实例）。

    为什么需要它：一个 Chrome 进程链只能登一个拼多多账号，两个店铺必须
    「两个端口 + 两个用户目录」。日常 Chrome 的 ``User Data`` 只能被一个实例占用，
    所以账号 B/C 统一用仓库旁独立目录（可被 ``--profile-dir`` 覆盖）。
    """
    from common.browser import ChromeLaunchError, launch_chrome_with_cdp, probe_cdp

    from .session.store import AccountStore, normalize_alias

    account = _account(args)
    if not account:
        print("需要 --account 指定这个 Chrome 属于哪个账号", file=sys.stderr)
        return 2
    port = int(args.port or 9223)
    cdp = f"http://127.0.0.1:{port}"
    profile_dir = (args.profile_dir or "").strip()
    use_daily_profile = bool(args.use_daily_profile)
    if not profile_dir and not use_daily_profile:
        # 默认给账号 B/C 用仓库旁独立目录：不与日常 Chrome 抢 User Data
        profile_dir = str(Path(".chrome_profiles") / normalize_alias(account))

    try:
        info = launch_chrome_with_cdp(
            cdp_url=cdp,
            user_data_dir=profile_dir or None,
            prefer_default_profile=use_daily_profile,
        )
    except ChromeLaunchError as exc:
        print(f"启动 Chrome 失败: {exc}", file=sys.stderr)
        print(
            "提示：日常 Chrome 若已开着且占用了 User Data，先完全退出，"
            "或者给这个账号加 --profile-dir <独立目录> 再登录一次。",
            file=sys.stderr,
        )
        return 1

    # 把 CDP 地址登记到账号上：之后 session watch 不给参数也能自动找到它。
    try:
        AccountStore().update_meta(account, cdp_url=cdp)
    except OSError:
        pass

    ready = probe_cdp(cdp)
    print(f"账号={normalize_alias(account)} cdp={cdp}")
    print(f"profile={profile_dir or '(日常 User Data)'}")
    print(json.dumps(info, ensure_ascii=False, indent=2, default=str))
    print(f"cdp_ready={ready}")
    print(f"\n下一步：在这个窗口里登录拼多多商家后台，然后："
          f"\n  python -m pdd session sync-browser --account \"{account}={port}\""
          f"\n  python -m pdd session watch --account \"{account}={port}\"")
    return 0 if ready else 1


def cmd_session_sync_browser(args: argparse.Namespace) -> int:
    """从 CDP 拉一次 Cookie 落盘（不做守护循环，适合定时任务里跑）。"""
    from .session.store import AccountStore
    from .session.watcher import CookieWatcher, WatchTarget, parse_watch_targets

    store = AccountStore()
    pairs = args.account or []
    targets = parse_watch_targets(pairs, default_cdp=args.cdp or "")
    if not targets:
        print("需要 --account 别名[=CDP端口]...", file=sys.stderr)
        return 2
    watcher = CookieWatcher(targets, store=store)
    results = watcher.tick()
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all(r.get("ok") for r in results) else 1


def cmd_session_watch(args: argparse.Namespace) -> int:
    """守护进程：持续把各账号浏览器里的 Cookie 同步回 Session 文件。"""
    from .session.store import AccountStore
    from .session.watcher import CookieWatcher, WatchTarget, parse_watch_targets

    store = AccountStore()
    targets = parse_watch_targets(args.account or [], default_cdp=args.cdp or "")
    if not targets:
        # 没显式给账号时，用索引里登记过 cdp_url 的账号自动组队。
        targets = [
            WatchTarget(alias=m.alias, cdp_url=m.cdp_url, shop_name=m.shop_name)
            for m in store.list_accounts()
            if m.cdp_url
        ]
    if not targets:
        print(
            "没有任何守护目标：用 --account 别名=端口 指定，"
            "或先给账号登记 CDP：session import-cookie --account X --cdp 9222",
            file=sys.stderr,
        )
        return 2
    watcher = CookieWatcher(targets, store=store, interval_sec=args.interval)
    if args.once:
        results = watcher.tick()
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if all(r.get("ok") for r in results) else 1
    watcher.run_forever()
    return 0



def cmd_session_refresh(args: argparse.Namespace) -> int:
    """手动刷新登录态：按**飞书店铺名**跑一遍「探测 → 必要时人工登录 → 验真 → 落盘」。

    为什么按店铺名而不是会话别名：账号文件和飞书店铺是两套命名（``哇爱-旗舰店``
    vs ``哇爱旗舰店``），按店铺名找账号是 ``pdd.session.refresh._binding`` 的职责，
    人手敲命令时不该去记文件名叫什么。

    三种退出码：0 = 全部成功；1 = 有店铺失败（看 status）；2 = 参数不对。
    """
    from .session.refresh import feishu_shops, known_shops, refresh_all, refresh_shop
    from .session.store import AccountStore

    if getattr(args, "list_shops", False):
        # 先列飞书里「渠道=拼多多」的店铺名：--shop 要用的是这个名字，
        # 不是本地会话文件名（哇爱-旗舰店）——两者差一个字就会 shop_not_found。
        names = feishu_shops()
        store = AccountStore()
        accounts = store.list_accounts()
        bound = {m.shop_name: m for m in accounts if m.shop_name}
        if names:
            print("飞书店铺名 → 本地会话")
            for name in names:
                meta = bound.get(name)
                print(f"  {name}  →  {meta.alias if meta else '（未导入）'}")
            loose = [m for m in accounts if not m.shop_name]
            if loose:
                print("\n已导入但没绑定飞书店铺名的会话（导入时没给 --shop）：")
                for m in loose:
                    print(f"  {m.alias}  cookies={m.cookie_count}  cdp={m.cdp_url or '-'}")
                print("  用 --shop 刷一次就会自动绑定上。")
            return 0

        # 飞书读不到（没配 PDD_SHOP_CONFIG_BASE / 网络不通）：退回本地索引。
        local = known_shops(store)
        if local:
            print("飞书店铺列表读不到，以下是本地已绑定的店铺名：")
            for name in local:
                print(f"  {name}")
            return 0
        print("飞书店铺列表读不到，本地也没有已绑定的 shop_name。", file=sys.stderr)
        print("先手动导入一次（带 --shop 才会绑定）：", file=sys.stderr)
        print("  python -m pdd session import-cookie --account 哇爱-旗舰店 "
              "--shop 哇爱旗舰店 --cdp http://127.0.0.1:9222 --cookie 'PASS_ID=...'",
              file=sys.stderr)
        return 1

    shops = [s.strip() for s in (args.shop or []) if s and s.strip()]
    # --shop 和 --all 互斥：两个都给会让人不清楚到底刷了哪些店。
    if bool(shops) == bool(getattr(args, "all_shops", False)):
        print("两种用法二选一：--shop 店铺名（可重复） 或 --all（--list-shops 看可选值）",
              file=sys.stderr)
        return 2

    force = bool(getattr(args, "force", False))
    results = refresh_all(force=force) if args.all_shops else [
        refresh_shop(s, force=force) for s in shops
    ]

    if getattr(args, "json", False):
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for row in results:
            print(
                f"{'OK  ' if row.get('ok') else 'FAIL'} {row.get('shop') or '-':<16} "
                f"status={row.get('status')}  cookies={row.get('cookie_count', 0)}  "
                f"checked={row.get('checked_at') or '-'}  "
                f"refreshed={row.get('refreshed_at') or '-'}"
            )
        if not results:
            print("没有可刷新的店铺：session refresh --list-shops 看当前索引")
    return 0 if results and all(row.get("ok") for row in results) else 1


def _parse_params(pairs: list[str] | None) -> dict[str, str]:
    """把 ``--param k=v`` 列表转 dict；缺 ``=`` 直接报参数错误。"""
    out: dict[str, str] = {}
    for raw in pairs or []:
        if "=" not in raw:
            raise SystemExit(f"--param 需要 k=v 形式，收到: {raw!r}")
        key, value = raw.split("=", 1)
        out[key] = value
    return out


def _emit(data: object, *, out: str | None, full: bool) -> int:
    """统一的输出策略：``--out`` 落盘完整响应；stdout 默认打摘要。"""
    if out:
        target = Path(out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"wrote {target}")
    if full:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        # 摘要：只打顶层键与大小，避免巨量 JSON 刷屏。
        if isinstance(data, dict):
            print(
                json.dumps(
                    {"keys": sorted(data.keys()), "size": len(json.dumps(data))},
                    ensure_ascii=False,
                )
            )
        else:
            print(json.dumps({"type": type(data).__name__}, ensure_ascii=False))
    return 0


def cmd_api(args: argparse.Namespace, session_file: Path) -> int:
    client = _load_client(session_file, anti_content=args.anti_content, account=_account(args))
    # 说明：``--referer`` 直接透传给 client，由 ``_default_headers`` 层覆盖；
    # 有些接口按页面 Referer 做权限判定，所以留着这个开关。
    try:
        if args.api_command == "get":
            data = client.api_get(
                args.path,
                params=_parse_params(args.param),
                referer=args.referer or None,
            )
        else:
            body = None
            if args.json:
                body = json.loads(args.json)
            elif args.json_file:
                body = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
            data = client.api_post(
                args.path,
                json_body=body,
                referer=args.referer or None,
            )
    except PddSessionExpiredError as exc:
        print(f"登录态失效: {exc}", file=sys.stderr)
        print(
            "请重新导入: python -m pdd session import-cookie --cookie '...'",
            file=sys.stderr,
        )
        return 1
    except PddApiError as exc:
        print(str(exc), file=sys.stderr)
        if exc.body:
            print(json.dumps(exc.body, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"--json 不是合法 JSON: {exc}", file=sys.stderr)
        return 1
    return _emit(data, out=args.out or None, full=bool(args.full))


def _read_anti_text(args: argparse.Namespace) -> str:
    """取 anti-content 原文：``--anti`` 直传，或 ``--anti-file`` 读文件。

    文件形态可以是 DevTools 的「Copy as cURL」全文，也可以是逐行的
    ``anti-content: ...`` / ``x-visit-time: ...`` 头列表，解析交给
    ``pdd.anti_content.parse_devtools``。
    """
    if getattr(args, "anti", ""):
        return args.anti
    path = getattr(args, "anti_file", "")
    if path:
        return Path(path).read_text(encoding="utf-8")
    return ""


def cmd_gallery_upload(args: argparse.Namespace, session_file: Path) -> int:
    """图片直传：签名 → 入口 → 收图，打印最终可访问 URL。

    实测（2026-11-26）：``get_signature`` 在**不带** ``anti-content`` 时能直接
    通过；反而带上一个已失效的值会被判 ``48143 非法请求``。所以这里把
    anti-content 做成可选：只有显式给了才注入。
    """
    client = _load_client(session_file, account=_account(args))
    anti_text = _read_anti_text(args)
    if anti_text:
        try:
            client.apply_anti_content(parse_devtools(anti_text))
        except AntiContentMissing as exc:
            # 给了但不完整：提示后继续裸跑，而不是直接失败。
            print(f"anti-content 解析失败（将不带它继续）: {exc}", file=sys.stderr)
            print(_ANTI_HELP, file=sys.stderr)

    galerie = PddGalerie(client, bucket_tag=args.bucket)
    try:
        host = None
        body = None
        signature = galerie.get_signature()
        host = galerie.get_upload_host()
        body = galerie.store_image(signature, args.image)
        url = galerie._extract_url(body)
        if not url:
            raise GalerieError("store_image 响应里找不到图片 URL", body=body)
    except GalerieError as exc:
        _report_galerie_error(exc, bucket=args.bucket)
        return 1
    except PddSessionExpiredError as exc:
        print(f"登录态失效: {exc}", file=sys.stderr)
        print(_SESSION_HELP, file=sys.stderr)
        return 1
    except PddApiError as exc:
        _report_galerie_error(exc, bucket=args.bucket)
        return 1

    meta = []
    if isinstance(body, dict):
        for key in ("width", "height", "size", "etag"):
            if key in body:
                meta.append(f"{key}={body[key]}")
    print(f"upload_host={host} bucket={args.bucket}")
    if meta:
        print("image " + " ".join(meta))
    print(f"url={url}")
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {target}")
    if args.full:
        print(json.dumps(body, ensure_ascii=False, indent=2))
    return 0


_ANTI_HELP = (
    "取法：Network 面板点 get_signature 请求 → 右键 Copy → Copy as cURL(bash)，\n"
    "存成文件后 --anti-file 指向它；或直接把 anti-content / x-visit-time 两行贴进来。\n"
    "注意：三个头（anti-content / x-visit-time / referer）必须来自同一次请求，\n"
    "且几分钟内有效、用一次就可能作废。"
)

_SESSION_HELP = "请重新导入: python -m pdd session import-cookie --cookie '...'"

# 错误码 → 可操作的处置建议。只列实测见过的，避免臆测。
_GALERIE_HINTS = {
    43001: "登录态失效，重新导入 Cookie",
    48005: "upload_sign 已过期：三步必须连着跑，不要缓存签名",
    48143: "anti-content 无效（过期/已用过/与 x-visit-time 或 referer 不配对），重新抓一个",
}


def _report_galerie_error(exc: Exception, *, bucket: str) -> None:
    """把链路错误翻译成人能直接执行的动作。"""
    code = getattr(exc, "code", None)
    print(f"上传失败: {exc}", file=sys.stderr)
    hint = _GALERIE_HINTS.get(code)
    if hint:
        print(f"建议: {hint}", file=sys.stderr)
    if code == 48143:
        print(_ANTI_HELP, file=sys.stderr)
    body = getattr(exc, "body", None)
    if body:
        print(json.dumps(body, ensure_ascii=False, indent=2), file=sys.stderr)
    print(f"（bucket_tag={bucket}）", file=sys.stderr)


def cmd_material_goods(args: argparse.Namespace, session_file: Path) -> int:
    """查商品素材信息（只读），打印素材 URL / 审核状态 / 线上 URL。"""
    client = _load_client(session_file, account=_account(args))
    try:
        mat = get_goods_material(client, args.goods_id, type_=args.type)
    except MaterialError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except PddSessionExpiredError as exc:
        print(f"登录态失效: {exc}", file=sys.stderr)
        print(_SESSION_HELP, file=sys.stderr)
        return 1
    except PddApiError as exc:
        print(f"查询失败: {exc}", file=sys.stderr)
        code = getattr(exc, "code", None)
        if code == 3000000:
            print("建议: goods_id 与 type 都是必填，缺一个就报参数校验失败", file=sys.stderr)
        if exc.body:
            print(json.dumps(exc.body, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    print(f"goods_id={args.goods_id} type={args.type}")
    if not mat.has_material:
        print("has_material=false  该素材位还没有素材")
        return 0
    print(f"material_id={mat.latest_material_id}")
    print(f"check_status={mat.check_status}  check_comment={mat.check_comment or '(无)'}")
    print(f"material={mat.latest_material}")
    print(f"online={mat.online_material or '(未上线)'}")
    if args.full and mat.raw:
        print(json.dumps(mat.raw, ensure_ascii=False, indent=2))
    return 0


def _draft_from_args(args: argparse.Namespace) -> GoodsDraft:
    """从命令行参数拼草稿。

    金额：CLI 按**元**输入（``--price 29.9``），内部转成分。
    重量：CLI 按**克**输入（``--weight 500``）；商品级 ``weight`` 要 kg（float），
    SKU 级 ``weight`` 要克（int）——两级单位不同，这里一次换算好，避免 4000000。
    """
    gallery = [GalleryImage(url=u.strip(), type=args.gallery_type)
               for u in (args.gallery or []) if u.strip()]
    weight_g = int(args.weight) if args.weight else 0
    price_cents = yuan_to_cents(args.price) if args.price else 0
    market_cents = yuan_to_cents(args.market_price) if args.market_price else 0
    return GoodsDraft(
        goods_id=args.goods_id,
        goods_commit_id=str(args.commit_id),
        goods_name=args.name,
        goods_desc=args.desc,
        warm_tips=args.warm_tips,
        cat_id=args.cat_id,
        cat_ids=args.cat_ids or [],
        cats=args.cats or [],
        propertys_tid=args.propertys_tid,
        image_url=args.image,
        gallery=gallery,
        market_price=market_cents,
        # 商品级 weight 单位 kg（float）
        weight=round(weight_g / 1000.0, 3),
        skus=[
            Sku(
                price=price_cents,
                multi_price=price_cents or market_cents,
                quantity=args.quantity,
                # SKU 级 weight 单位克（int）
                weight=weight_g,
            )
        ],
        cost_template_id=args.cost_template_id,
    )


def cmd_publish(args: argparse.Namespace, session_file: Path) -> int:
    """商品保存（save）与正式提交（submit）。

    ``--dry-run`` 只组装并打印请求体，不发请求——先用它确认结构，再真跑。
    """
    draft = _draft_from_args(args)
    body = build_body(draft)

    if args.dry_run:
        print(f"[dry-run] {len(body)} 字段，未发送")
        for key in ("goods_id", "goods_commit_id", "goods_name", "cat_id",
                    "image_url", "gallery", "market_price", "weight"):
            value = json.dumps(body.get(key), ensure_ascii=False)
            print(f"  {key:<18}= {value[:90]}")
        print(f"  skus[0]           = {json.dumps(body['skus'][0], ensure_ascii=False)[:160]}")
        if args.out:
            target = Path(args.out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"  wrote {target}")
        return 0

    client = _load_client(session_file, account=_account(args))
    gc = GoodsCommit(client)
    action = "保存草稿" if args.publish_command == "save" else "正式提交"
    print(f"{action}: goods_id={draft.goods_id} commit_id={draft.goods_commit_id}")
    try:
        if args.publish_command == "save":
            data = gc.save(draft)
        else:
            data = gc.submit(body)
    except CommitError as exc:
        print(f"失败: {exc}", file=sys.stderr)
        hint = exc.hint()
        if hint:
            print(f"建议: {hint}", file=sys.stderr)
        if exc.body:
            print(json.dumps(exc.body, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    except PddSessionExpiredError as exc:
        print(f"登录态失效: {exc}", file=sys.stderr)
        print(_SESSION_HELP, file=sys.stderr)
        return 1

    print("结果:", json.dumps(data, ensure_ascii=False))
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {target}")
    return 0 if data.get("success") else 1


def cmd_publish_create(args: argparse.Namespace, session_file: Path) -> int:
    """申请一个新的商品 ID（create_new），打印 goods_id + goods_commit_id。

    这是发布链路的第一步：拿到两个 ID 后再用 ``publish save`` 填内容、
    ``publish submit`` 发布。
    """
    client = _load_client(session_file, account=_account(args))
    try:
        created = create_goods(client)
    except CommitError as exc:
        print(f"创建失败: {exc}", file=sys.stderr)
        hint = exc.hint()
        if hint:
            print(f"建议: {hint}", file=sys.stderr)
        return 1
    except PddSessionExpiredError as exc:
        print(f"登录态失效: {exc}", file=sys.stderr)
        print(_SESSION_HELP, file=sys.stderr)
        return 1

    print(f"goods_id={created.goods_id}")
    print(f"goods_commit_id={created.goods_commit_id}")
    if created.goods_sn:
        print(f"goods_sn={created.goods_sn}")
    print("\n下一步：")
    print(f"  py -3 -m pdd publish save --goods-id {created.goods_id} "
          f"--commit-id {created.goods_commit_id} --name 商品标题 ...")
    return 0


def cmd_login(args: argparse.Namespace, session_file: Path) -> int:
    """登录：Cookie 导入 / 会话探针 / 浏览器登录三选一。

    默认行为是「先探针，掉了才登录」——批量跑时不至于每条商品都开一次浏览器。
    """
    try:
        if args.cookie:
            result = login_with_cookie(args.cookie, session_path=session_file)
        else:
            result = ensure_login(
                session_path=session_file,
                cdp_url=args.cdp,
                force=bool(args.force),
                account=args.account or None,
                password=args.password or None,
                phone=args.phone or None,
                mode=args.mode or "auto",
                auto_launch=not args.no_launch,
                timeout_sec=args.timeout,
                poll_sec=args.poll,
            )
    except PddLoginError as exc:
        print(f"登录失败: {exc}", file=sys.stderr)
        return 1

    print(
        f"ok mode={result.get('mode')} session={result.get('session')} "
        f"cookies={result.get('cookie_count')} "
        f"token_present={result.get('token_present')}"
    )
    if result.get("final_url"):
        print(f"final_url={result['final_url']}")
    probe = result.get("probe") or {}
    print(f"probe={'ok' if probe.get('ok') else probe.get('reason', 'unknown')}")
    if args.full:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_goods_verify(args: argparse.Namespace, session_file: Path) -> int:
    """上架后校验：公开商品页是否可访问 + 素材审核状态。"""
    client = None
    if not args.no_session:
        client = PddClient(account=_account(args), session_path=session_file)
        try:
            client.load_session(session_file)
        except (OSError, ValueError, FileNotFoundError) as exc:
            print(f"（忽略 Session：{exc}）只做公开页校验", file=sys.stderr)
            client = None
    result = verify_published(
        args.goods_id,
        client=client,
        expect_title=args.expect_title or None,
        allow_pending=not args.strict,
        timeout=args.timeout,
    )
    payload = result.to_dict()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {target}")
    return 0 if result.ok else 1


def cmd_anti(args: argparse.Namespace) -> int:
    """anti-content：采集 / 查看缓存 / 清缓存。

    被风控的查询类接口（商品列表、素材中心、上下架）需要它；
    主上架链路不需要，所以这条命令是「按需」用的。
    """
    from .anti_content import (
        AntiContentMissing,
        DEFAULT_ANTI_TTL_MS,
        capture_via_cdp,
        load_cached_anti,
        resolve_anti_cache_path,
        save_cached_anti,
    )

    if args.anti_command == "show":
        path = resolve_anti_cache_path()
        anti = load_cached_anti()
        if anti is None:
            print(f"缓存无效或不存在: {path}")
            return 1
        print(f"cache={path}\nreferer={anti.referer}\nlen={len(anti.value)}")
        ua = (anti.extra_headers or {}).get("user-agent", "")
        print(f"ua={ua[:60]}")
        return 0

    if args.anti_command == "clear":
        path = resolve_anti_cache_path()
        if path.is_file():
            path.unlink()
            print(f"cleared: {path}")
        else:
            print(f"no cache: {path}")
        return 0

    # capture
    if not args.force:
        cached = load_cached_anti(ttl_ms=int(args.ttl_min * 60 * 1000))
        if cached is not None:
            print(f"cache hit（{len(cached.value)} 字符）；要重采加 --force")
            return 0
    try:
        anti = capture_via_cdp(args.cdp, wait_ms=int(args.wait * 1000))
    except AntiContentMissing as exc:
        print(f"采集失败: {exc}", file=sys.stderr)
        return 1
    path = save_cached_anti(anti)
    ttl_min = DEFAULT_ANTI_TTL_MS // 60000
    print(f"captured len={len(anti.value)} referer={anti.referer}\n→ {path}（默认 {ttl_min} 分钟内有效）")
    return 0


def _print_commit_items(items: list) -> None:
    """提交单列表的终端输出（对齐现有 CLI 的「人读」风格）。"""
    if not items:
        print("(空)")
        return
    for item in items:
        print(
            f"goods={item.goods_id} commit={item.goods_commit_id} "
            f"{item.status_text} cat={item.cat_id} {item.goods_name[:24]}"
        )


def _print_goods_items(items: list) -> None:
    if not items:
        print("(空)")
        return
    for item in items:
        price = item.price_min_yuan
        print(
            f"goods={item.goods_id} 拼单价={price} 单买价={item.group_price_min_yuan} "
            f"库存={item.quantity} {'在售' if item.is_onsale else '已下架'} "
            f"{item.goods_name[:24]}"
        )


def cmd_goods_admin(args: argparse.Namespace, session_file: Path) -> int:
    """商品管理子命令：list / commits / onsale / offsale / batch-*。"""
    from . import goods_admin as ga

    client = _load_client(session_file, account=_account(args))
    try:
        if args.goods_command == "list":
            page = ga.list_goods(
                client,
                page=args.page,
                size=args.size,
                is_onsale=None if args.onsale is None else int(args.onsale),
                sold_out=None if getattr(args, "sold_out", None) is None else int(args.sold_out),
                keyword=args.keyword or None,
            )
            if args.json:
                print(json.dumps(
                    {
                        "total": page.total,
                        "items": [
                            {
                                "goods_id": g.goods_id,
                                "goods_name": g.goods_name,
                                "price_yuan": g.price_min_yuan,
                                "group_price_yuan": g.group_price_min_yuan,
                                "quantity": g.quantity,
                                "is_onsale": g.is_onsale,
                                "cat_id": g.cat_id,
                            }
                            for g in page.items
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                ))
            else:
                print(f"total={page.total}")
                _print_goods_items(page.items)
            return 0

        if args.goods_command == "commits":
            items = ga.list_commits(client, start=args.start, length=args.length)
            if args.json:
                print(json.dumps(
                    [
                        {
                            "goods_id": i.goods_id,
                            "goods_commit_id": i.goods_commit_id,
                            "goods_name": i.goods_name,
                            "check_status": i.check_status,
                            "status_text": i.status_text,
                            "cat_id": i.cat_id,
                        }
                        for i in items
                    ],
                    ensure_ascii=False,
                    indent=2,
                ))
            else:
                _print_commit_items(items)
            return 0

        if args.goods_command == "check":
            data = ga.check_on_sale(client, args.goods_id)
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0

        if args.goods_command == "onsale":
            result = ga.onsale(
                client, args.goods_id, verify_risk=not getattr(args, "no_verify_risk", False)
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1

        if args.goods_command == "offsale":
            result = ga.offsale(client, args.goods_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1

        if args.goods_command == "batch-onsale":
            result = ga.batch_onsale(client, args.goods_id or [])
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1

        if args.goods_command == "batch-offsale":
            result = ga.batch_offsale(client, args.goods_id or [])
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1

        if args.goods_command == "latest":
            rows = ga.latest_goods(
                client,
                limit=int(args.limit),
                include_commits=not getattr(args, "no_commits", False),
            )
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                if not rows:
                    print("(空)")
                for row in rows:
                    print(
                        f"{row['goods_id']}  {row['state']:<6} cat={row['cat_id']}  "
                        f"{row['goods_name'][:28]}"
                    )
            return 0

        if args.goods_command == "price":

            result = ga.update_price(
                client,
                args.goods_id,
                args.commit_id,
                cat_id=args.cat_id,
                price=args.price,
                group_price=args.group_price,
                market_price=args.market_price,
                quantity=args.quantity,
                weight_g=args.weight_g,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1

    except (PddApiError, PddSessionExpiredError, ga.GoodsAdminError, AntiContentMissing) as exc:
        print(f"失败: {exc}", file=sys.stderr)
        return 1
    return 2


def cmd_material_admin(args: argparse.Namespace, session_file: Path) -> int:
    """素材中心：列表查询 / 写短标题。"""
    from .material import (
        MaterialError,
        query_materials,
        set_short_title,
    )

    client = _load_client(session_file, account=_account(args))
    try:
        if args.material_command == "query":
            total, items = query_materials(
                client,
                page=args.page,
                page_size=args.page_size,
                goods_id=args.goods_id or None,
            )
            print(f"total={total}")
            for item in items:
                flag = "★短标题" if item.is_short_title else ""
                print(
                    f"goods={item.goods_id} type={item.type_}({item.type_name}) "
                    f"status={item.check_status} {flag} {item.content[:60]}"
                )
            return 0

        if args.material_command == "short-title":
            result = set_short_title(client, args.goods_id, args.title)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
    except (MaterialError, PddApiError, PddSessionExpiredError) as exc:
        print(f"失败: {exc}", file=sys.stderr)
        return 1
    return 2


def cmd_publish_run(args: argparse.Namespace, session_file: Path) -> int:

    """一条命令跑完整闭环：登录 → 图片 → 建壳 → 保存 → 提交 → 校验。"""
    task = json.loads(Path(args.task_params_file).read_text(encoding="utf-8"))
    if not isinstance(task, dict):
        print("task-params-file 根节点须为对象", file=sys.stderr)
        return 2

    if args.auto_login:
        try:
            login = ensure_login(session_path=session_file, cdp_url=args.cdp)
            print(f"登录: mode={login.get('mode')} session={login.get('session')}")
        except PddLoginError as exc:
            print(f"登录失败: {exc}", file=sys.stderr)
            return 1

    options = PublishOptions(
        do_submit=not args.dry_run,
        verify=not args.no_verify,
        asset_dir=Path(args.asset_dir) if args.asset_dir else None,
        report_path=Path(args.report) if args.report else None,
        clone_from=int(args.clone_from) or None,
        clone_commit_id=args.clone_commit_id or None,
    )
    # 显式构造 client 传给编排层：这样跑批过程中刷新的 Cookie 会实时落回该账号文件。
    publish_client = PddClient(account=_account(args), session_path=session_file)
    try:
        publish_client.load_session(session_file)
    except (OSError, ValueError, FileNotFoundError) as exc:
        print(f"load session failed: {exc}", file=sys.stderr)
        return 1
    try:
        report = publish_from_task_params(task, options=options, client=publish_client)
    except (PublishError, CommitError, GalerieError, PddSessionExpiredError) as exc:
        hint = exc.hint() if isinstance(exc, CommitError) else ""
        print(f"上架失败: {exc}", file=sys.stderr)
        if hint:
            print(f"建议: {hint}", file=sys.stderr)
        return 1
    finally:
        # 收尾兜底：把本轮最后一次 Cookie 变化写盘（含防抖窗口内的待写内容）。
        # 放 finally 里是因为失败路径同样可能刷过 Cookie（失败往往正是被风控）。
        publish_client.flush()

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report.get("report_path"):
        print(f"report={report['report_path']}")
    return 0 if report.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pdd",
        description="拼多多商家后台客户端（Cookie Session + 通用接口调试）",
    )
    parser.add_argument(
        "--session",
        default=None,
        help=f"Session 文件路径（默认 {_session_path()}）",
    )
    # 多账号统一入口：别名决定用哪个店铺的 Session，并开启 Cookie 自动回写。
    # 与 ``login`` 子命令里的 ``--account``（登录账号名/手机号）语义不同，故意分开 dest。
    parser.add_argument(
        "-A",
        "--account",
        dest="session_account",
        default=None,
        metavar="ALIAS",
        help="会话账号别名（如 哇爱-旗舰店），指向 pdd/.pdd_sessions/<别名>.json",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def _add_account(p: argparse.ArgumentParser, *, long_name: str = "--account") -> None:
        """给子命令挂上「会话账号别名」参数。

        为什么用 ``default=argparse.SUPPRESS``：子解析器若不设 SUPPRESS，
        它会把默认值写回 namespace，覆盖掉父级已经解析的 ``--account``
        （``python -m pdd -A 店A session show`` 就会莫名其妙丢掉账号）。
        """
        p.add_argument(
            "-A",
            long_name,
            dest="session_account",
            default=argparse.SUPPRESS,
            metavar="ALIAS",
            help="会话账号别名（指向 pdd/.pdd_sessions/<别名>.json）",
        )

    # --- session ---
    session_p = sub.add_parser("session", help="Session 导入 / 查看 / 清理 / 多账号")
    session_sub = session_p.add_subparsers(dest="session_command", required=True)

    import_cookie_p = session_sub.add_parser(
        "import-cookie", help="从 DevTools Cookie 头导入（推荐）"
    )
    import_cookie_p.add_argument(
        "--cookie",
        required=True,
        help='Cookie 头，如 "PASS_ID=...; SUB_PASS_ID=...; JSESSIONID=..."',
    )
    import_cookie_p.add_argument("--shop", default="", help="店铺名（多账号时便于对照）")
    import_cookie_p.add_argument("--mall", default="", help="拼多多 mall_id（可选，对账用）")
    import_cookie_p.add_argument("--cdp", default="", help="该账号的 CDP 地址（watch 用）")
    import_cookie_p.add_argument(
        "--set-default", action="store_true", dest="set_default",
        help="导入后设为默认账号",
    )
    _add_account(import_cookie_p)

    import_browser_p = session_sub.add_parser("import-browser", help="CDP 附着导入")
    import_browser_p.add_argument(
        "--cdp",
        default=None,
        help="默认环境变量 PDD_CHROME_CDP",
    )
    _add_account(import_browser_p)

    show_p = session_sub.add_parser("show", help="查看本地 Session 摘要（脱敏）")
    _add_account(show_p)
    clear_p = session_sub.add_parser("clear", help="删除本地 Session 文件")
    _add_account(clear_p)

    list_p = session_sub.add_parser("list", help="列出所有账号（多账号概览）")
    list_p.add_argument("--full", action="store_true", help="附带 Cookie 名字清单")

    default_p = session_sub.add_parser("default", help="把账号设为默认")
    _add_account(default_p)

    launch_p = session_sub.add_parser(
        "launch-chrome", help="给某个账号单独拉一个带调试端口的 Chrome（多账号必备）"
    )
    _add_account(launch_p)
    launch_p.add_argument("--port", type=int, default=9223, help="调试端口，默认 9223")
    launch_p.add_argument(
        "--profile-dir", default="", dest="profile_dir",
        help="独立的 Chrome 用户目录（默认 .chrome_profiles/<账号>）",
    )
    launch_p.add_argument(
        "--use-daily-profile", action="store_true", dest="use_daily_profile",
        help="复用日常 Chrome 的 User Data（要求日常 Chrome 已完全退出）",
    )

    sync_browser_p = session_sub.add_parser(
        "sync-browser", help="从 CDP 拉一次最新 Cookie 并落盘（可放定时任务）"
    )
    sync_browser_p.add_argument(
        "--account", action="append", default=[], metavar="ALIAS[=CDP]",
        help="账号[=端口]，可重复；不给则用 --cdp",
    )
    sync_browser_p.add_argument("--cdp", default="", help="所有账号共用的 CDP 地址")

    watch_p = session_sub.add_parser(
        "watch", help="守护：持续把浏览器 Cookie 同步回各账号文件"
    )
    watch_p.add_argument(
        "--account", action="append", default=[], metavar="ALIAS[=CDP]",
        help="账号[=端口]，可重复，如 --account 哇爱A=9222 --account 哇爱B=9223",
    )
    watch_p.add_argument("--cdp", default="", help="所有账号共用的 CDP 地址")
    watch_p.add_argument("--interval", type=float, default=None, help="轮询间隔秒（默认 20）")
    watch_p.add_argument("--once", action="store_true", help="只跑一轮就退出")

    refresh_p = session_sub.add_parser(
        "refresh", help="手动刷新登录态（按飞书店铺名；必要时开浏览器人工登录）"
    )
    refresh_p.add_argument(
        "--shop", action="append", default=[], metavar="NAME",
        help="飞书「销售店铺」名，可重复：--shop 哇爱旗舰店 --shop 哇爱昶安母婴专卖店",
    )
    refresh_p.add_argument(
        "--all", action="store_true", dest="all_shops",
        help="刷新索引里所有已绑定 shop_name 的账号",
    )
    refresh_p.add_argument(
        "--force", action="store_true",
        help="跳过本地探针，强制开浏览器重新采集/登录（本地看着有效但服务端已掉线时用）",
    )
    refresh_p.add_argument("--json", action="store_true", help="输出 JSON")
    refresh_p.add_argument(
        "--list-shops", action="store_true", dest="list_shops",
        help="只列出当前可刷新的店铺名（不执行刷新）",
    )


    # --- api ---
    api_p = sub.add_parser("api", help="打任意接口做抓包验证")
    api_sub = api_p.add_subparsers(dest="api_command", required=True)

    get_p = api_sub.add_parser("get", help="GET 请求")
    get_p.add_argument("--path", required=True, help="接口路径，照抄 Network 面板")
    get_p.add_argument("--param", action="append", default=[], help="查询参数 k=v，可重复")
    get_p.add_argument("--referer", default="", help="覆盖 Referer")
    get_p.add_argument("--anti-content", default="", help="手工粘贴抓包里的 anti-content")
    get_p.add_argument("--out", default="", help="完整响应写入路径")
    get_p.add_argument("--full", action="store_true", help="stdout 打印完整 JSON")
    _add_account(get_p, long_name="--session-account")

    post_p = api_sub.add_parser("post", help="POST 请求")
    post_p.add_argument("--path", required=True, help="接口路径，照抄 Network 面板")
    post_p.add_argument("--json", default="", help="请求体 JSON 字符串")
    post_p.add_argument("--json-file", default="", help="请求体 JSON 文件（优先于 --json）")
    post_p.add_argument("--referer", default="", help="覆盖 Referer")
    post_p.add_argument("--anti-content", default="", help="手工粘贴抓包里的 anti-content")
    post_p.add_argument("--out", default="", help="完整响应写入路径")
    post_p.add_argument("--full", action="store_true", help="stdout 打印完整 JSON")
    _add_account(post_p, long_name="--session-account")

    # --- gallery ---
    gallery_p = sub.add_parser("gallery", help="图片素材上传（galerie 三段式直传）")
    gallery_sub = gallery_p.add_subparsers(dest="gallery_command", required=True)

    upload_p = gallery_sub.add_parser("upload", help="上传一张图片并打印图片 URL")
    upload_p.add_argument("image", help="本地图片路径")
    upload_p.add_argument("--bucket", default=DEFAULT_BUCKET_TAG,
                          help=f"存储桶，默认 {DEFAULT_BUCKET_TAG}")
    upload_p.add_argument("--anti", default="",
                          help="直接粘贴 anti-content 原文（含 x-visit-time 行）")
    upload_p.add_argument("--anti-file", default="",
                          help="从文件读 anti-content（支持整段 Copy as cURL）")
    upload_p.add_argument("--out", default="", help="完整响应写入路径")
    upload_p.add_argument("--full", action="store_true", help="stdout 打印完整 JSON")
    _add_account(upload_p, long_name="--session-account")

    # --- material ---
    material_p = sub.add_parser("material", help="商品素材信息（只读查询）")
    material_sub = material_p.add_subparsers(dest="material_command", required=True)

    goods_mat_p = material_sub.add_parser("goods", help="查某个商品的素材信息")
    goods_mat_p.add_argument("--goods-id", type=int, required=True, help="商品 ID")
    goods_mat_p.add_argument("--type", type=int, default=DEFAULT_MATERIAL_TYPE,
                             help=f"素材位，默认 {DEFAULT_MATERIAL_TYPE}")
    goods_mat_p.add_argument("--full", action="store_true", help="打印完整响应 JSON")
    _add_account(goods_mat_p, long_name="--session-account")

    mat_query_p = material_sub.add_parser("query", help="素材中心列表（含短标题素材位）")
    mat_query_p.add_argument("--page", type=int, default=1)
    mat_query_p.add_argument("--page-size", type=int, default=10, dest="page_size")
    mat_query_p.add_argument("--goods-id", type=int, default=0, dest="goods_id",
                             help="只看某个商品")
    _add_account(mat_query_p, long_name="--session-account")

    short_title_p = material_sub.add_parser(
        "short-title", help="写素材中心短标题（解 submit 的 1000132）"
    )
    short_title_p.add_argument("--goods-id", type=int, required=True)
    short_title_p.add_argument("--title", required=True, help="8~20 个字符")
    _add_account(short_title_p, long_name="--session-account")

    # --- anti ---
    anti_p = sub.add_parser("anti", help="anti-content 采集 / 查看 / 清理")
    anti_sub = anti_p.add_subparsers(dest="anti_command", required=True)
    anti_capture_p = anti_sub.add_parser(
        "capture", help="从已登录 Chrome 采一份（缓存 8 分钟）"
    )
    anti_capture_p.add_argument("--cdp", default=None, help="CDP 地址，默认 PDD_CHROME_CDP")
    anti_capture_p.add_argument("--force", action="store_true", help="忽略缓存强制重采")
    anti_capture_p.add_argument("--ttl-min", type=float, default=8.0, dest="ttl_min",
                                help="缓存有效期分钟（默认 8）")
    anti_capture_p.add_argument("--wait", type=float, default=9.0,
                                help="最多等多久抓到（秒，默认 9）")
    anti_sub.add_parser("show", help="看缓存摘要")
    anti_sub.add_parser("clear", help="删缓存")


    # --- publish ---
    publish_p = sub.add_parser("publish", help="商品保存 / 正式提交")
    publish_sub = publish_p.add_subparsers(dest="publish_command", required=True)

    def _common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--goods-id", type=int, required=True, help="商品 ID")
        p.add_argument("--commit-id", required=True, help="商品编辑版本号（goods_commit_id）")
        p.add_argument("--name", default="", help="商品标题")
        p.add_argument("--desc", default="", help="详情 HTML")
        p.add_argument("--warm-tips", default="", dest="warm_tips", help="温馨提示")
        p.add_argument("--cat-id", type=int, default=0, dest="cat_id", help="末级类目 ID")
        p.add_argument("--cat-ids", type=int, nargs="*", default=None,
                       dest="cat_ids", help="四级类目 ID，空格分隔")
        p.add_argument("--cats", nargs="*", default=None,
                       help="四级类目名称，空格分隔；占位用 -")
        p.add_argument("--propertys-tid", type=int, default=0, dest="propertys_tid",
                       help="类目属性模板 ID")
        p.add_argument("--image", default="", help="主图 URL（单张）")
        p.add_argument("--gallery", nargs="*", default=None, help="图集 URL，空格分隔")
        p.add_argument("--gallery-type", type=int, default=1, dest="gallery_type",
                       help="图集 type，整数且 >=1，默认 1")
        p.add_argument("--price", default="", help="售价（元），如 29.9")
        p.add_argument("--market-price", default="", dest="market_price",
                       help="市场价（元）")
        p.add_argument("--quantity", type=int, default=0, help="库存")
        p.add_argument("--weight", default="", help="重量（克）")
        p.add_argument("--cost-template-id", type=int, default=0, dest="cost_template_id",
                       help="运费模板 ID")
        p.add_argument("--dry-run", action="store_true", dest="dry_run",
                       help="只组装并打印，不发请求")
        p.add_argument("--out", default="", help="把组装好的 body 写入文件")
        _add_account(p, long_name="--session-account")

    publish_sub.add_parser("create", help="申请新商品 ID（create_new）")
    _add_account(publish_sub.choices["create"], long_name="--session-account")
    _common(publish_sub.add_parser("save", help="保存草稿（edit，要求宽松）"))
    _common(publish_sub.add_parser("submit", help="正式提交（v2 submit，严格）"))

    run_p = publish_sub.add_parser("run", help="完整闭环上架（登录→传图→建壳→保存→提交→校验）")
    run_p.add_argument("--task-params-file", required=True, help="商品参数字典 JSON（中文键）")
    run_p.add_argument("--cdp", default=None, help="登录用 CDP 地址")
    run_p.add_argument("--asset-dir", default=None, help="本地图片根目录")
    run_p.add_argument("--report", default=None, help="报告落盘路径")
    run_p.add_argument("--dry-run", action="store_true", help="只保存草稿，不正式提交")
    run_p.add_argument("--no-verify", action="store_true", help="不做线上校验")
    run_p.add_argument("--skip-login", action="store_true", dest="no_login",
                       help="跳过登录（直接复用本地 Session）")
    run_p.add_argument(
        "--clone-from", type=int, default=0, dest="clone_from",
        help="克隆路径：源商品 goods_id（继承详情图/素材/短标题，真机已打通）",
    )
    run_p.add_argument(
        "--clone-commit-id", default="", dest="clone_commit_id",
        help="克隆路径：源商品的 goods_commit_id（建议给，不带偶尔 HTTP 500）",
    )
    _add_account(run_p, long_name="--session-account")


    # --- login ---
    login_p = sub.add_parser("login", help="登录（会话探针 → 浏览器登录 → Cookie 落盘）")
    login_p.add_argument("--cookie", default="", help="手工 Cookie 头（给了就只导入不登录）")
    login_p.add_argument("--cdp", default=None, help="CDP 地址，默认 PDD_CHROME_CDP")
    login_p.add_argument("--account", default="", help="账号名/手机号（默认 PDD_LOGIN_ACCOUNT）")
    login_p.add_argument("--password", default="", help="密码（默认 PDD_LOGIN_PASSWORD）")
    login_p.add_argument("--phone", default="", help="短信登录手机号（默认 PDD_LOGIN_PHONE）")
    login_p.add_argument(
        "--mode",
        default="auto",
        choices=["auto", "qr", "password", "sms"],
        help="登录方式：qr=扫码（最省事）/ password=账号密码+验证码 / sms=手机短信 / auto",
    )
    login_p.add_argument("--force", action="store_true", help="跳过探针直接重新登录")
    login_p.add_argument("--no-launch", action="store_true", dest="no_launch",
                         help="不自动拉起 Chrome（只附着已开着的 CDP）")
    login_p.add_argument("--timeout", type=float, default=None, help="等待登录超时秒数")
    login_p.add_argument("--poll", type=float, default=3.0, help="轮询间隔秒")
    login_p.add_argument("--full", action="store_true", help="打印完整摘要")
    # login 的 --account 已经是「登录账号名/手机号」，会话别名只能用长名，避免歧义。
    _add_account(login_p, long_name="--session-account")

    # --- goods ---
    goods_p = sub.add_parser("goods", help="商品维度操作（校验 / 列表 / 上下架）")
    goods_sub = goods_p.add_subparsers(dest="goods_command", required=True)
    verify_p = goods_sub.add_parser("verify", help="校验商品是否在线 + 素材审核状态")
    verify_p.add_argument("--goods-id", type=int, required=True, help="商品 ID")
    verify_p.add_argument("--expect-title", default="", help="期望标题（做包含校验）")
    verify_p.add_argument("--timeout", type=float, default=20, help="抓页面超时秒")
    verify_p.add_argument("--strict", action="store_true", help="审核中也判失败")
    verify_p.add_argument("--no-session", action="store_true", dest="no_session",
                          help="不读 Session，只做公开页校验")
    verify_p.add_argument("--out", default="", help="结果写入路径")
    _add_account(verify_p, long_name="--session-account")

    list_p = goods_sub.add_parser("list", help="商品列表（vodka，需要 anti-content）")
    list_p.add_argument("--page", type=int, default=1)
    list_p.add_argument("--size", type=int, default=20)
    list_p.add_argument("--onsale", type=int, default=1,
                        help="1=在售 0=已下架（默认 1）")
    list_p.add_argument("--sold-out", type=int, default=0, dest="sold_out",
                        help="1=已售罄 0=有货（默认 0）")
    list_p.add_argument("--keyword", default="", help="商品名关键词（服务端过滤）")
    list_p.add_argument("--json", action="store_true", help="输出 JSON")
    _add_account(list_p, long_name="--session-account")

    commits_p = goods_sub.add_parser("commits", help="草稿/提交单列表（不需要 anti-content）")
    commits_p.add_argument("--start", type=int, default=0)
    commits_p.add_argument("--length", type=int, default=20)
    commits_p.add_argument("--json", action="store_true", help="输出 JSON")
    _add_account(commits_p, long_name="--session-account")

    check_p = goods_sub.add_parser("check", help="上架前置校验（只读）")
    check_p.add_argument("--goods-id", type=int, required=True)
    _add_account(check_p, long_name="--session-account")

    for name, help_text in (
        ("onsale", "单个上架"),
        ("offsale", "单个下架"),
    ):
        p = goods_sub.add_parser(name, help=help_text)
        p.add_argument("--goods-id", type=int, required=True)
        if name == "onsale":
            p.add_argument("--no-verify-risk", action="store_true",
                           dest="no_verify_risk", help="跳过 antiRisk/verify 前置")
        _add_account(p, long_name="--session-account")

    for name, help_text in (
        ("batch-onsale", "批量上架"),
        ("batch-offsale", "批量下架"),
    ):
        p = goods_sub.add_parser(name, help=help_text)
        p.add_argument("--goods-id", type=int, nargs="+", required=True,
                       help="商品 ID，空格分隔")
        _add_account(p, long_name="--session-account")

    price_p = goods_sub.add_parser(
        "price", help="改价/改库存（走 update_goods_commit_info，局部更新不会冲掉详情图）"
    )
    price_p.add_argument("--goods-id", type=int, required=True)

    price_p.add_argument("--commit-id", required=True, help="该商品的 goods_commit_id")
    price_p.add_argument("--cat-id", type=int, required=True, dest="cat_id",
                         help="末级类目 ID（接口必填）")
    price_p.add_argument("--price", type=int, default=None, help="单买价（分）")
    price_p.add_argument("--group-price", type=int, default=None, dest="group_price",
                         help="拼单价（分）")
    price_p.add_argument("--market-price", type=int, default=None, dest="market_price",
                         help="参考价（分）")
    price_p.add_argument("--quantity", type=int, default=None, help="库存")
    price_p.add_argument("--weight-g", type=int, default=None, dest="weight_g",
                         help="SKU 重量（克）")
    _add_account(price_p, long_name="--session-account")

    latest_p = goods_sub.add_parser(
        "latest", help="按 goods_id 倒序拿最新商品（新建商品取 ID 用）"
    )
    latest_p.add_argument("-n", "--limit", type=int, default=10, help="取几条，默认 10")
    latest_p.add_argument("--no-commits", action="store_true", dest="no_commits",
                          help="只查在售/下架，不合并草稿与审核中")
    latest_p.add_argument("--json", action="store_true", help="输出 JSON")
    _add_account(latest_p, long_name="--session-account")




    return parser


def main(argv: list[str] | None = None) -> int:
    # 延迟导入：让 ``--help`` 不依赖 dotenv 安装（与其他业务包一致在同一处加载）。
    from common.envload import load_envs

    load_envs("pdd")

    parser = build_parser()
    args = parser.parse_args(argv)
    account = _account(args)
    # 路径解析：--session 显式指定 > 账号别名 > 环境变量 > 包内默认。
    if account:
        session_file = _session_path(account)
    elif args.session:
        session_file = Path(args.session)
    else:
        session_file = _session_path()

    if args.command == "session":
        if args.session_command == "import-cookie":
            return cmd_session_import_cookie(args, session_file)
        if args.session_command == "import-browser":
            return cmd_session_import_browser(args, session_file)
        if args.session_command == "show":
            return cmd_session_show(args, session_file)
        if args.session_command == "clear":
            return cmd_session_clear(args, session_file)
        if args.session_command == "list":
            return cmd_session_list(args)
        if args.session_command == "default":
            return cmd_session_default(args)
        if args.session_command == "launch-chrome":
            return cmd_session_launch_chrome(args)
        if args.session_command == "sync-browser":
            return cmd_session_sync_browser(args)
        if args.session_command == "watch":
            return cmd_session_watch(args)
        if args.session_command == "refresh":
            return cmd_session_refresh(args)
    if args.command == "api":
        return cmd_api(args, session_file)
    if args.command == "gallery":
        if args.gallery_command == "upload":
            return cmd_gallery_upload(args, session_file)
    if args.command == "material":
        if args.material_command == "goods":
            return cmd_material_goods(args, session_file)
        return cmd_material_admin(args, session_file)
    if args.command == "anti":
        return cmd_anti(args)
    if args.command == "publish":
        if args.publish_command == "create":
            return cmd_publish_create(args, session_file)
        if args.publish_command == "run":
            # --skip-login 的 dest 是 no_login，这里换算成 auto_login
            args.auto_login = not bool(getattr(args, "no_login", False))
            return cmd_publish_run(args, session_file)
        return cmd_publish(args, session_file)
    if args.command == "login":
        return cmd_login(args, session_file)
    if args.command == "goods":
        if args.goods_command == "verify":
            return cmd_goods_verify(args, session_file)
        return cmd_goods_admin(args, session_file)
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
