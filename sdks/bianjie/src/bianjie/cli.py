"""命令行入口：登录、Session 复用、deviceId、词根 demand。

子命令
------
- `login`：登录并保存 Session（deviceId 从配置/设备库解析）
- `get` / `post`：加载 Session 调业务接口；过期可自动重登
- `demand root-list|keywords|goods-by-root|goods-by-keyword|pin`：词根接口（biplugs）
- `verify dy-root`：手动单类目验词根+关键词（不写飞书）
- `device collect`：用 Playwright 按浏览器采集指纹并落库
- `device list`：查看本地设备库
- `device show`：按当前配置解析将使用的 deviceId
- `session import-browser`：CDP 导出浏览器 Cookie → Session（测试免 login）

设备 ID 配置方式
----------------
1. `BIANJIE_DEVICE_ID`：显式指定（最高优先级）
2. 否则用 `BIANJIE_MACHINE`（默认主机名）+ `BIANJIE_BROWSER`（默认 chrome）
   去 `bianjie/.bianjie_devices.json` 查找
3. 找不到 → 提示先 `device collect`
默认采集走本机 Google Chrome（Playwright channel=chrome），不下载 Chromium。

第三方库 / 标准库说明见各 import 旁注释。
"""

from __future__ import annotations

# argparse：命令行参数解析（子命令树）。
import argparse

# json：格式化打印接口响应。
import json

# os：读环境变量。
import os

# sys：stderr / 退出码。
import sys

# typing.Any：CLI 打印解密后的任意 JSON 结构。
from typing import Any

# Path：判断 Session 文件是否已存在，用于 login 风控提示。
from pathlib import Path

from taskhub_core.envload import load_envs

from .client import DEFAULT_SESSION_PATH, LoginError, SessionExpiredError, BianjieClient
from .demand import DemandApiError
from .verify import verify_dy_root_keywords
from .device.collect import ensure_device_id
from .device.store import (
    DEFAULT_DEVICES_PATH,
    default_machine,
    list_devices,
    resolve_device_id,
    upsert_device,
)
from .session.import_cookies import (
    SessionImportError,
    format_cdp_setup_help,
    import_browser_session,
    import_cookie_header,
)


def _require_env(name: str) -> str:
    """读取必填环境变量；缺失时直接退出。"""
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"missing required env: {name}")
    return value


def _mask_token(token: str | None) -> str:
    """脱敏 token，避免完整 JWT 进终端历史。"""
    if not token:
        return "(none)"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-6:]}"


def _session_path() -> str:
    return os.getenv("BIANJIE_SESSION_FILE", "").strip() or str(DEFAULT_SESSION_PATH)


def _devices_path() -> str:
    return os.getenv("BIANJIE_DEVICES_FILE", "").strip() or str(DEFAULT_DEVICES_PATH)


def _browser_from_env() -> str:
    return os.getenv("BIANJIE_BROWSER", "chrome").strip() or "chrome"


def _machine_from_env() -> str:
    return os.getenv("BIANJIE_MACHINE", "").strip() or default_machine()


def _ensure_device_id_from_config(*, headless: bool = True) -> str:
    """登录前解析 deviceId：配置/设备库优先，没有则自动采集并落库。"""
    try:
        return ensure_device_id(
            explicit=os.getenv("BIANJIE_DEVICE_ID"),
            machine=_machine_from_env(),
            browser=_browser_from_env(),
            path=_devices_path(),
            headless=headless,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"deviceId 不可用: {exc}") from exc


def _resolve_device_id_from_config() -> str:
    """只读解析（不自动采集）。用于 show 等场景。"""
    try:
        return resolve_device_id(
            explicit=os.getenv("BIANJIE_DEVICE_ID"),
            machine=_machine_from_env(),
            browser=_browser_from_env(),
            path=_devices_path(),
        )
    except LookupError as exc:
        raise SystemExit(str(exc)) from exc
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def _min_plugs_interval_ms_from_env() -> float:
    """biplugs 最小请求间隔；对齐前端约 1s 窗口，降低连打痕迹。详见 docs/风控说明.md。"""
    raw = os.getenv("BIANJIE_MIN_PLUGS_INTERVAL_MS", "1000").strip()
    if not raw:
        return 1000.0
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 1000.0


def _build_client_from_env() -> BianjieClient:
    domain = os.getenv("BIANJIE_DOMAIN", "waai.ecbis.cn").strip() or "waai.ecbis.cn"
    api_base = os.getenv("BIANJIE_API_BASE", "https://biprodapi.ecbis.cn/prod").strip()
    # plugs_base：词根/市场数据网关；与登录 api_base 分离。
    plugs_base = os.getenv(
        "BIANJIE_PLUGS_BASE", "https://biplugs.ecbis.cn/prod"
    ).strip() or "https://biplugs.ecbis.cn/prod"
    return BianjieClient(
        domain=domain,
        api_base=api_base,
        plugs_base=plugs_base,
        min_plugs_interval_ms=_min_plugs_interval_ms_from_env(),
    )


def _load_client(session_file: str) -> BianjieClient:
    """加载 Session；失败时给出可执行的下一步提示。"""
    client = _build_client_from_env()
    try:
        client.load_session(session_file)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        raise SystemExit(
            f"load session failed: {exc}\n请先执行: python -m bianjie login"
        ) from exc
    return client


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_demand_root_list(args: argparse.Namespace, session_file: str) -> int:
    """词根需求归类：按 platform 自动选 TX/DY 接口。"""
    client = _load_client(session_file)
    try:
        data = client.root_key_list_auto(
            platform=args.platform,
            cate_id=args.cate_id,
            date=args.date,
            dates_type=args.dates_type,
            use_gpt=args.use_gpt,
            first_cate_id=args.first_cate_id,
            shop_platform=args.shop_platform,
            shop_id=args.shop_id,
            json_url=args.json_url,
        )
    except DemandApiError as exc:
        print(
            f"demand failed code={exc.code} content={exc.content} trace={exc.trace}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"demand error: {exc}", file=sys.stderr)
        return 1
    _print_json(data)
    return 0


def cmd_demand_keywords(args: argparse.Namespace, session_file: str) -> int:
    """词根分析：按词根拉关键词列表。"""
    client = _load_client(session_file)
    roots = list(args.root or [])
    try:
        if str(args.platform).upper() == "DY":
            data = client.get_dy_keyword_by_root(
                platform=args.platform,
                cate_id=args.cate_id,
                date=args.date,
                dates_type=args.dates_type,
                root_word_list=roots,
                use_ai=args.use_ai,
                json_url=args.json_url,
            )
        else:
            data = client.get_keyword_by_root(
                platform=args.platform,
                cate_id=args.cate_id,
                date=args.date,
                dates_type=args.dates_type,
                root_word_list=roots,
                use_ai=args.use_ai,
                json_url=args.json_url,
            )
    except DemandApiError as exc:
        print(
            f"demand failed code={exc.code} content={exc.content} trace={exc.trace}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"demand error: {exc}", file=sys.stderr)
        return 1
    _print_json(data)
    return 0


def cmd_demand_goods_by_root(args: argparse.Namespace, session_file: str) -> int:
    """词根分析：按词根拉商品。"""
    client = _load_client(session_file)
    roots = list(args.root or [])
    try:
        if str(args.platform).upper() == "DY":
            data = client.get_dy_goods_info_by_dy_root(
                platform=args.platform,
                cate_id=args.cate_id,
                month=args.month,
                dates_type=args.dates_type,
                root_word_list=roots,
            )
        else:
            data = client.get_goods_info_by_root(
                platform=args.platform,
                cate_id=args.cate_id,
                month=args.month,
                dates_type=args.dates_type,
                root_word_list=roots,
            )
    except DemandApiError as exc:
        print(
            f"demand failed code={exc.code} content={exc.content} trace={exc.trace}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"demand error: {exc}", file=sys.stderr)
        return 1
    _print_json(data)
    return 0


def cmd_demand_goods_by_keyword(args: argparse.Namespace, session_file: str) -> int:
    """词根分析：按关键词拉商品。"""
    client = _load_client(session_file)
    words = list(args.keyword or [])
    try:
        if str(args.platform).upper() == "DY":
            data = client.get_dy_goods_list_by_keyword(
                platform=args.platform,
                cate_id=args.cate_id,
                start_date=args.start_date,
                end_date=args.end_date,
                days_type=args.days_type,
                key_word=words,
            )
        else:
            data = client.get_goods_info_by_keyword(
                platform=args.platform,
                cate_id=args.cate_id,
                month=args.month,
                dates_type=args.dates_type,
                root_word_list=words,
            )
    except DemandApiError as exc:
        print(
            f"demand failed code={exc.code} content={exc.content} trace={exc.trace}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"demand error: {exc}", file=sys.stderr)
        return 1
    _print_json(data)
    return 0


def cmd_demand_pin(args: argparse.Namespace, session_file: str) -> int:
    """拼图 getPinPicture。"""
    client = _load_client(session_file)
    try:
        data = client.get_pin_picture(
            key_word=args.keyword,
            page_now=args.page_now,
            page_size=args.page_size,
        )
    except DemandApiError as exc:
        print(
            f"demand failed code={exc.code} content={exc.content} trace={exc.trace}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"demand error: {exc}", file=sys.stderr)
        return 1
    _print_json(data)
    return 0


def cmd_login(session_file: str) -> int:
    """登录并把 Cookie/token 落到 session 文件。

    若当前电脑+浏览器还没有指纹记录，会先自动采集再登录。
    """
    # 风控提示：已有 Session 时优先复用，减少重复 login 触发多端互踢 / 异常登录痕迹。
    if Path(session_file).is_file():
        print(
            f"提示: 已存在 Session 文件 {session_file}。"
            "日常调业务请优先 python -m bianjie get/demand（load_session），"
            "仅在失效或换设备时再 login。详见 docs/风控说明.md",
            flush=True,
        )
    username = _require_env("BIANJIE_USERNAME")
    password = _require_env("BIANJIE_PASSWORD")
    print(
        f"检查设备指纹 machine={_machine_from_env()} browser={_browser_from_env()} ...",
        flush=True,
    )
    device_id = _ensure_device_id_from_config(headless=True)
    print(f"使用 device_id={device_id[:16]}...", flush=True)

    client = _build_client_from_env()
    try:
        body = client.login(username, password, device_id)
    except LoginError as exc:
        print(
            f"login failed code={exc.code} content={exc.content} trace={exc.trace}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"login error: {exc}", file=sys.stderr)
        return 1

    saved = client.save_session(session_file)
    print(
        "login ok "
        f"code={body.get('code')} domain={body.get('domain')} "
        f"trace={body.get('trace')} token={_mask_token(client.token)} "
        f"session={saved} device_id={device_id[:16]}..."
    )
    return 0


def cmd_request(method: str, path: str, session_file: str, data_json: str | None) -> int:
    """加载 Session 请求业务接口；过期时用配置解析出的 deviceId 重登。"""
    client = _build_client_from_env()
    try:
        client.load_session(session_file)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"load session failed: {exc}", file=sys.stderr)
        print("请先执行: python -m bianjie login", file=sys.stderr)
        return 1

    payload = json.loads(data_json) if data_json else None
    username = os.getenv("BIANJIE_USERNAME", "").strip()
    password = os.getenv("BIANJIE_PASSWORD", "").strip()

    try:
        # 过期重登也需要 deviceId：库没有则自动采。
        device_id = _ensure_device_id_from_config(headless=True)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        device_id = ""

    try:
        if username and password and device_id:
            resp = client.request_with_relogin(
                method,
                path,
                username=username,
                password=password,
                device_id=device_id,
                session_path=session_file,
                json_body=payload if method.upper() == "POST" and payload is not None else None,
                data={} if method.upper() == "POST" and payload is None else None,
            )
        else:
            if method.upper() == "GET":
                resp = client.get(path)
            else:
                resp = (
                    client.post(path, json=payload)
                    if payload is not None
                    else client.post(path, data={})
                )
            if client.is_auth_expired(resp):
                print(
                    "session expired。请配置账号与 device（BIANJIE_DEVICE_ID 或 device collect）后重试。",
                    file=sys.stderr,
                )
                client.clear_session(session_file)
                return 1
    except SessionExpiredError as exc:
        print(f"session expired even after re-login: code={exc.code}", file=sys.stderr)
        return 1
    except LoginError as exc:
        print(
            f"re-login failed code={exc.code} content={exc.content} trace={exc.trace}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"request error: {exc}", file=sys.stderr)
        return 1

    print(f"HTTP {resp.status_code}")
    try:
        print(json.dumps(resp.json(), ensure_ascii=False, indent=2))
    except ValueError:
        print(resp.text)
    return 0 if resp.ok else 1


def cmd_device_collect(browser: str, headless: bool) -> int:
    """打开 BI 站点同源页采集 deviceId（优先读 localStorage，与 DevTools 一致）。"""
    from .device.collect import collect_device_id

    machine = _machine_from_env()
    try:
        device_id = collect_device_id(browser, headless=headless)
        source = os.getenv("_BIANJIE_LAST_DEVICE_SOURCE", "site")
        record = upsert_device(
            device_id=device_id,
            machine=machine,
            browser=browser,
            source=source,
            path=_devices_path(),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"device collect failed: {exc}", file=sys.stderr)
        return 1

    print(
        "device collected "
        f"machine={record['machine']} browser={record['browser']} "
        f"source={record['source']} device_id={record['device_id']} "
        f"store={_devices_path()}"
    )
    print(
        "提示: .env 设 BIANJIE_BROWSER=chrome。"
        "若仍与日常 Chrome DevTools 不一致，请用同一窗口 CDP 附着："
        "BIANJIE_CHROME_CDP=http://127.0.0.1:9222"
        "（或 python -m bianjie device import --value <DevTools里的值>）"
    )
    return 0


def cmd_device_import(value: str, browser: str) -> int:
    """把 DevTools / 抓包得到的 deviceId 直接写入设备库（最稳妥对齐方式）。"""
    machine = _machine_from_env()
    try:
        record = upsert_device(
            device_id=value.strip(),
            machine=machine,
            browser=browser,
            source="manual-import",
            path=_devices_path(),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"device import failed: {exc}", file=sys.stderr)
        return 1
    print(
        "device imported "
        f"machine={record['machine']} browser={record['browser']} "
        f"device_id={record['device_id']}"
    )
    return 0


def cmd_device_list() -> int:
    """打印本地设备库。"""
    rows = list_devices(_devices_path())
    if not rows:
        print(f"（空）设备库: {_devices_path()}")
        print("先执行: python -m bianjie device collect --browser chrome")
        return 0
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


def cmd_verify_dy_root(args: argparse.Namespace, session_file: str) -> int:
    """手动单类目：DY 词根归类 → 本地筛需求类型 → 关键词（不写飞书）。"""
    client = _load_client(session_file)
    demand_id = args.demand_id
    try:
        result = verify_dy_root_keywords(
            client,
            cate_id=args.cate_id,
            first_cate_id=args.first_cate_id,
            date=args.date,
            dates_type=args.dates_type,
            demand_type=args.demand_type,
            demand_id=demand_id,
            use_gpt=args.use_gpt,
            use_ai=args.use_ai,
            max_roots=args.max_roots,
            platform=args.platform,
        )
    except DemandApiError as exc:
        print(
            f"demand failed code={exc.code} content={exc.content} trace={exc.trace}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"verify error: {exc}", file=sys.stderr)
        return 1

    if result["filter"]["matched_count"] == 0:
        print(
            "警告: 未匹配到需求类型对应词根。"
            f"样例字段={result['root_payload_meta'].get('sample_field_names')}。"
            "可加 --demand-id 或检查 --demand-type。",
            file=sys.stderr,
        )

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}", flush=True)
    print(text)
    return 0


def cmd_device_show() -> int:
    """按当前配置显示将用于登录的 deviceId。"""
    try:
        device_id = _resolve_device_id_from_config()
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "machine": _machine_from_env(),
                "browser": _browser_from_env(),
                "device_id": device_id,
                "explicit_env": bool(os.getenv("BIANJIE_DEVICE_ID", "").strip()),
                "store": _devices_path(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bianjie",
        description="边界BI 客户端：登录 / Session / 按电脑+浏览器管理 deviceId",
    )
    parser.add_argument(
        "--session",
        default=None,
        help=f"Session 文件路径（默认 {_session_path()}）",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("login", help="登录并保存 Cookie 到 Session 文件")

    get_p = sub.add_parser("get", help="加载 Session 后 GET")
    get_p.add_argument("path", help="接口路径，如 /auth/info")

    post_p = sub.add_parser("post", help="加载 Session 后 POST")
    post_p.add_argument("path", help="接口路径")
    post_p.add_argument("--json", dest="json_body", default=None, help="JSON 请求体")

    device_p = sub.add_parser("device", help="deviceId 采集与查询")
    device_sub = device_p.add_subparsers(dest="device_command", required=True)

    collect_p = device_sub.add_parser(
        "collect",
        help="打开 BI 站点采集（读 localStorage / 站点 fp.esm）并落库",
    )
    collect_p.add_argument(
        "--browser",
        default=None,
        help="chrome/msedge/firefox/webkit（默认 chrome）",
    )
    collect_p.add_argument(
        "--headed",
        action="store_true",
        help="有头模式（默认无头）",
    )

    import_p = device_sub.add_parser(
        "import",
        help="把 DevTools 里的 __ignore_device_id 直接写入设备库",
    )
    import_p.add_argument("--value", required=True, help="两段哈希，逗号分隔")
    import_p.add_argument("--browser", default=None, help="默认 chrome")

    device_sub.add_parser("list", help="列出本地设备库")
    device_sub.add_parser("show", help="按当前配置解析 deviceId")

    # demand：词根需求归类 / 词根分析（打 biplugs，成功自动解密）
    demand_p = sub.add_parser("demand", help="词根需求归类 / 词根分析")
    demand_sub = demand_p.add_subparsers(dest="demand_command", required=True)

    root_list_p = demand_sub.add_parser("root-list", help="词根需求归类 rootKeyList*")
    root_list_p.add_argument("--platform", required=True, help="TX 或 DY")
    root_list_p.add_argument("--cate-id", required=True)
    root_list_p.add_argument("--date", required=True, help="YYYYMM / YYYYMMDD / 30|14|7")
    root_list_p.add_argument("--dates-type", required=True, help="month|week|day|30|14|7")
    root_list_p.add_argument("--use-gpt", type=int, default=0)
    root_list_p.add_argument("--first-cate-id", required=True)
    root_list_p.add_argument("--shop-platform", default=None)
    root_list_p.add_argument("--shop-id", default=None)
    root_list_p.add_argument("--json-url", default=None)

    kw_p = demand_sub.add_parser("keywords", help="按词根拉关键词 get*KeyWordByRoot")
    kw_p.add_argument("--platform", required=True)
    kw_p.add_argument("--cate-id", required=True)
    kw_p.add_argument("--date", required=True)
    kw_p.add_argument("--dates-type", required=True)
    kw_p.add_argument("--root", action="append", required=True, help="可重复：--root 词1 --root 词2")
    kw_p.add_argument("--use-ai", action="store_true")
    kw_p.add_argument("--json-url", default=None)

    gbr_p = demand_sub.add_parser("goods-by-root", help="按词根拉商品")
    gbr_p.add_argument("--platform", required=True)
    gbr_p.add_argument("--cate-id", required=True)
    gbr_p.add_argument("--month", required=True, help="YYYY-MM")
    gbr_p.add_argument("--dates-type", required=True)
    gbr_p.add_argument("--root", action="append", required=True)

    gbk_p = demand_sub.add_parser("goods-by-keyword", help="按关键词拉商品")
    gbk_p.add_argument("--platform", required=True)
    gbk_p.add_argument("--cate-id", required=True)
    gbk_p.add_argument("--keyword", action="append", required=True)
    gbk_p.add_argument("--month", default=None, help="TX 必填，YYYY-MM")
    gbk_p.add_argument("--dates-type", default=None, help="TX 必填")
    gbk_p.add_argument("--start-date", default=None, help="DY 必填")
    gbk_p.add_argument("--end-date", default=None, help="DY 必填")
    gbk_p.add_argument("--days-type", default=None, help="DY 必填")

    pin_p = demand_sub.add_parser("pin", help="拼图 getPinPicture")
    pin_p.add_argument("--keyword", required=True)
    pin_p.add_argument("--page-now", type=int, default=1)
    pin_p.add_argument("--page-size", type=int, default=100)

    # verify：影刀词根采集的单条接口验证（不写飞书）
    verify_p = sub.add_parser("verify", help="手动配置单条验证")
    verify_sub = verify_p.add_subparsers(dest="verify_command", required=True)
    dy_root_p = verify_sub.add_parser(
        "dy-root",
        help="DY 单类目：词根归类 + 本地筛需求类型 + 关键词",
    )
    dy_root_p.add_argument("--platform", default="DY")
    dy_root_p.add_argument(
        "--cate-id",
        default=None,
        help="叶子类目 ID（或环境变量 BIANJIE_VERIFY_CATE_ID）",
    )
    dy_root_p.add_argument(
        "--first-cate-id",
        default=None,
        help="一级类目 ID（或 BIANJIE_VERIFY_FIRST_CATE_ID）",
    )
    dy_root_p.add_argument(
        "--date",
        default=None,
        help="日期值（或 BIANJIE_VERIFY_DATE）",
    )
    dy_root_p.add_argument(
        "--dates-type",
        default=None,
        help="month|week|day|30|14|7（或 BIANJIE_VERIFY_DATES_TYPE）",
    )
    dy_root_p.add_argument(
        "--demand-type",
        default=None,
        help="需求类型文案，如 定制需求（或 BIANJIE_VERIFY_DEMAND_TYPE）",
    )
    dy_root_p.add_argument(
        "--demand-id",
        type=int,
        default=None,
        help="若已知 demand 数字 id，优先按 id 筛选",
    )
    dy_root_p.add_argument("--use-gpt", type=int, default=0)
    dy_root_p.add_argument("--use-ai", action="store_true")
    dy_root_p.add_argument("--max-roots", type=int, default=5)
    dy_root_p.add_argument("--out", default=None, help="可选：结果写入 JSON 文件")

    # session：从浏览器导入 Cookie，避免测试 login 挤掉 SSO
    session_p = sub.add_parser("session", help="Session 导入（测试用）")
    session_sub = session_p.add_subparsers(dest="session_command", required=True)
    import_cookie_p = session_sub.add_parser(
        "import-cookie",
        help="从 DevTools Cookie 请求头导入 Session（日常 Chrome 推荐）",
    )
    import_cookie_p.add_argument(
        "--cookie",
        required=True,
        help='Cookie 头内容，如 BI-token=...; rsid=...（可含 "Cookie:" 前缀）',
    )

    import_browser_p = session_sub.add_parser(
        "import-browser",
        help="CDP 附着（仅非默认 user-data-dir；日常 Chrome 请用 import-cookie）",
    )
    import_browser_p.add_argument(
        "--cdp",
        default=None,
        help="CDP 地址（默认 BIANJIE_CHROME_CDP，如 http://127.0.0.1:9222）",
    )

    return parser


def _print_session_import_ok(path: Path | str, payload: dict) -> None:
    n = len(payload.get("cookies") or [])
    print(
        f"imported {n} cookies → {path}; token={_mask_token(payload.get('token'))}"
    )
    print("测试请直接 get/demand/脚本 load_session，不要再 login（避免挤掉浏览器）。")


def cmd_session_import_cookie(args: argparse.Namespace, session_file: str) -> int:
    """从 DevTools Cookie 头导入，适合日常桌面 Chrome。"""
    try:
        path, payload = import_cookie_header(args.cookie, session_path=session_file)
    except SessionImportError as exc:
        print(f"session import failed: {exc}", file=sys.stderr)
        return 1
    _print_session_import_ok(path, payload)
    return 0


def cmd_session_import_browser(args: argparse.Namespace, session_file: str) -> int:
    """CDP 导入；日常默认配置在新版 Chrome 下通常不可用。"""
    cdp = (args.cdp or os.getenv("BIANJIE_CHROME_CDP", "")).strip()
    out = session_file
    if not cdp:
        print("缺少 CDP：请设置 BIANJIE_CHROME_CDP 或传 --cdp。\n", file=sys.stderr)
        print(format_cdp_setup_help(), file=sys.stderr)
        return 1
    try:
        path, payload = import_browser_session(cdp_url=cdp, session_path=out)
    except SessionImportError as exc:
        print(f"session import failed: {exc}", file=sys.stderr)
        print("\n" + format_cdp_setup_help(), file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"session import failed: {exc}", file=sys.stderr)
        return 1
    _print_session_import_ok(path, payload)
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口。未给子命令时默认 login。"""
    load_envs("bianjie")
    parser = build_parser()
    args = parser.parse_args(argv)
    session_file = args.session or _session_path()
    command = args.command or "login"

    if command == "login":
        return cmd_login(session_file)
    if command == "get":
        return cmd_request("GET", args.path, session_file, None)
    if command == "post":
        return cmd_request("POST", args.path, session_file, args.json_body)
    if command == "device":
        if args.device_command == "collect":
            browser = args.browser or _browser_from_env()
            return cmd_device_collect(browser, headless=not args.headed)
        if args.device_command == "import":
            browser = args.browser or _browser_from_env()
            return cmd_device_import(args.value, browser)
        if args.device_command == "list":
            return cmd_device_list()
        if args.device_command == "show":
            return cmd_device_show()
    if command == "demand":
        if args.demand_command == "root-list":
            return cmd_demand_root_list(args, session_file)
        if args.demand_command == "keywords":
            return cmd_demand_keywords(args, session_file)
        if args.demand_command == "goods-by-root":
            return cmd_demand_goods_by_root(args, session_file)
        if args.demand_command == "goods-by-keyword":
            if str(args.platform).upper() == "DY":
                if not args.start_date or not args.end_date or not args.days_type:
                    print(
                        "DY goods-by-keyword 需要 --start-date --end-date --days-type",
                        file=sys.stderr,
                    )
                    return 1
            elif not args.month or not args.dates_type:
                print("TX goods-by-keyword 需要 --month --dates-type", file=sys.stderr)
                return 1
            return cmd_demand_goods_by_keyword(args, session_file)
        if args.demand_command == "pin":
            return cmd_demand_pin(args, session_file)
    if command == "verify":
        if args.verify_command == "dy-root":
            # 手动配置：CLI 优先，否则读 BIANJIE_VERIFY_* 
            args.cate_id = args.cate_id or os.getenv("BIANJIE_VERIFY_CATE_ID", "").strip()
            args.first_cate_id = (
                args.first_cate_id
                or os.getenv("BIANJIE_VERIFY_FIRST_CATE_ID", "").strip()
            )
            args.date = args.date or os.getenv("BIANJIE_VERIFY_DATE", "").strip()
            args.dates_type = (
                args.dates_type or os.getenv("BIANJIE_VERIFY_DATES_TYPE", "").strip()
            )
            args.demand_type = (
                args.demand_type or os.getenv("BIANJIE_VERIFY_DEMAND_TYPE", "").strip()
            )
            missing = [
                n
                for n, v in [
                    ("--cate-id / BIANJIE_VERIFY_CATE_ID", args.cate_id),
                    ("--first-cate-id / BIANJIE_VERIFY_FIRST_CATE_ID", args.first_cate_id),
                    ("--date / BIANJIE_VERIFY_DATE", args.date),
                    ("--dates-type / BIANJIE_VERIFY_DATES_TYPE", args.dates_type),
                    ("--demand-type / BIANJIE_VERIFY_DEMAND_TYPE", args.demand_type),
                ]
                if not v
            ]
            if missing:
                print("缺少配置: " + ", ".join(missing), file=sys.stderr)
                return 1
            if args.demand_id is None:
                raw_id = os.getenv("BIANJIE_VERIFY_DEMAND_ID", "").strip()
                if raw_id:
                    args.demand_id = int(raw_id)
            return cmd_verify_dy_root(args, session_file)
    if command == "session":
        if args.session_command == "import-cookie":
            return cmd_session_import_cookie(args, session_file)
        if args.session_command == "import-browser":
            return cmd_session_import_browser(args, session_file)
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
