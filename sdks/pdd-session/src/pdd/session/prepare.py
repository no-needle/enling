"""拼多多采集和上架共享会话准备，账号选择和登录逻辑只维护一份。

调用方仅提供会话字段。这里保留原来登录后重读会话及异常传播行为，不导入商品发布代码。
"""

from __future__ import annotations

import os  # 读取设备登录配置，不在任务中重复保存凭据。
from pathlib import Path  # 约束本地会话路径的参数类型。
from typing import Any, Protocol  # 结构化类型允许已有上架配置和采集选项共用一套实现。

from taskhub_core.runlog import get_logger
from ..client import PddClient
from ..errors import PublishError

logger = get_logger("pdd.auto_run")


class _SessionOptions(Protocol):
    """只约定登录所需字段，采集端无需构建包含商品和发布选项的对象。"""

    account: str | None
    cdp_url: str | None
    session_path: str | Path | None
    auto_login: bool
    login_account: str | None
    login_password: str | None
    login_phone: str | None


def _sync_cookies_to_browser(cli: PddClient, *, cdp_url: str | None = None) -> dict[str, Any]:
    """把 Session 文件里的 Cookie 灌进已启动的 Chrome，并验证浏览器里确实登录了。

    anti-content 已改由 ``pdd-anti-content`` 生成，不再依赖浏览器采集；但自动
    登录和会话刷新仍需要浏览器：新 profile 里没有 Cookie 时会停在登录页，所以
    这里把磁盘 Cookie 通过 CDP 注入浏览器，再打开商家后台确认登录态。注入是
    幂等的：重复跑只是覆盖同名 Cookie。

    :return: ``{"ok": bool, "cookie_count": int, "url": str, "reason": str}``
    """
    try:
        from playwright.sync_api import sync_playwright  # 附着现有浏览器以同步设备会话。
    except ImportError:  # pragma: no cover
        return {"ok": False, "cookie_count": 0, "url": "", "reason": "未安装 playwright"}

    from ..anti_content import resolve_cdp_url_for_anti

    cdp = resolve_cdp_url_for_anti(cdp_url)

    # 转成 Playwright ``add_cookies`` 要的形状。
    # ``expires`` 为 -1（会话 Cookie）时 Playwright 要 None，传 -1 会报参数错误。
    cookies: list[dict[str, Any]] = []
    for c in cli.session.cookies:
        if not c.name:
            continue
        expires = c.expires
        cookies.append(
            {
                "name": c.name,
                "value": c.value or "",
                "domain": c.domain or ".pinduoduo.com",
                "path": c.path or "/",
                "expires": None if expires in (None, -1) else float(expires),
                "httpOnly": False,
                "secure": bool(c.secure),
                "sameSite": "Lax",
            }
        )
    if not cookies:
        return {"ok": False, "cookie_count": 0, "url": "", "reason": "Session 里没有 Cookie"}

    result: dict[str, Any] = {"ok": False, "cookie_count": len(cookies), "url": "", "reason": ""}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(cdp)
            contexts = browser.contexts
            ctx = contexts[0] if contexts else browser.new_context()
            ctx.add_cookies(cookies)

            page = ctx.new_page()
            # 用商品列表页做验证：未登录会被 302 到 /login，已登录会停在 goods 页。
            page.goto(
                "https://mms.pinduoduo.com/goods/goods_list",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            page.wait_for_timeout(1500)
            url = page.url or ""
            result["url"] = url
            # 判定：URL 里带 /login 就是没登录；同时看一眼有没有 PASS_ID
            has_pass = any(c.get("name") == "PASS_ID" for c in ctx.cookies())
            logged_in = "/login" not in url.lower() and has_pass
            result["ok"] = logged_in
            if not logged_in:
                result["reason"] = "注入 Cookie 后浏览器仍停在登录页（Cookie 可能已失效）"
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001 — 注入失败不阻断，交给后续环节报真因
        result["reason"] = "%s: %s" % (type(exc).__name__, exc)
    return result


def _ensure_browser(opts: _SessionOptions, *, shop: str) -> dict[str, Any]:
    """拉起带 CDP 的 Chrome，返回 ``ensure_automation_chrome_cdp`` 的结果。

    为什么在**登录之前**做这一步
    ---------------------------
    浏览器只负责自动登录和会话刷新；anti-content 已改由 pdd-anti-content 生成。
    这里先拉起浏览器，后续 ``ensure_login`` 和 Cookie 同步复用同一个 CDP 窗口。
    这样登录模块不必自己再启动一份浏览器，避免 profile 冲突。

    用 ``ensure_automation_chrome_cdp``（不是 ``ensure_chrome_cdp``）的原因：
    前者固定 ``.chrome_automation_profile`` + ``prefer_default_profile=False``，
    符合 AGENTS.md「运行期操作窗不得落日常 User Data」的硬性规定。
    只有一次性 Cookie 同步才允许读日常目录。

    起不来时**不抛**：让调用方继续走，后面的 ``ensure_login`` 会给出
    「连不上 CDP」这种更具体的错误，比在这里吞掉更有诊断价值。
    """
    try:
        from taskhub_browser.launch import ensure_automation_chrome_cdp

        return ensure_automation_chrome_cdp(opts.cdp_url, auto_launch=True)
    except Exception as exc:  # noqa: BLE001 — 起不来不阻断，交给登录环节报真因
        logger.warning(
            "步骤:拉起浏览器失败 shop=%s %s: %s", shop, type(exc).__name__, exc
        )
        return {"launched": False, "cdp_url": opts.cdp_url}


def _strip_channel_suffix(text: str) -> str:
    """剥掉店铺名里带的**渠道后缀**，返回纯店铺名。

    为什么需要
    ----------
    飞书「销售店铺」列经常把渠道一起写进去：

        哇爱旗舰店_拼多多
        哇爱旗舰店-拼多多

    但 ``AccountStore`` 里登记的 shop_name 是 ``哇爱旗舰店``（不带渠道）。
    直接拿带后缀的串去匹配必然对不上，``normalize_alias`` 又会把它原样拼成
    ``pdd_哇爱旗舰店_拼多多``，然后报 ``session file not found``
    （2026-12-08 踩到）。

    只剥**已知渠道后缀**，不做模糊删除：店铺名本身可能就含下划线或数字，
    乱删会误伤。剥完是空串时保留原值。
    """
    value = str(text or "").strip()
    if not value:
        return value
    for suffix in (
        "_拼多多", "-拼多多", "拼多多",
        "_抖音", "-抖音", "抖音",
        "_抖店", "-抖店", "抖店",
        "_天猫", "-天猫", "天猫",
        "_淘宝", "-淘宝", "淘宝",
        "_快手", "-快手", "快手",
        "_小红书", "-小红书", "小红书",
    ):
        if value.endswith(suffix) and len(value) > len(suffix):
            return value[: -len(suffix)].strip(" -_")
    return value


def _login_account_shop_stem(text: str) -> str:
    """恩零 子账号常写成 ``店铺:角色``（如 ``哇爱旗舰店:数据员``）。

    Session 文件按店铺登记，冒号后的角色名不能进文件名；取出冒号前的店铺干名。
    """
    value = str(text or "").strip()
    if not value:
        return ""
    for sep in (":", "："):
        if sep in value:
            stem = value.split(sep, 1)[0].strip()
            if stem and stem != value:
                return stem
    return ""


def _account_alias_probes(text: str) -> list[str]:
    """生成别名查找候选：原串 → 去渠道后缀 → 子账号店铺干名 → 干名再去渠道。"""
    probes: list[str] = []
    for probe in (
        text,
        _strip_channel_suffix(text),
        _login_account_shop_stem(text),
        _strip_channel_suffix(_login_account_shop_stem(text)),
    ):
        value = str(probe or "").strip()
        if value and value not in probes:
            probes.append(value)
    return probes


def _resolve_account_alias(query: str) -> str:
    """把「店铺名 / 别名 / 显示名 / 店铺:角色」解析成 ``AccountStore`` 认可的那个别名。

    为什么需要这一步
    ----------------
    ``pdd/.pdd_sessions/accounts.json`` 里，账号是有三套名字的：

    .. code-block:: json

        "哇爱-旗舰店": {
          "alias": "哇爱-旗舰店",          ← 决定 session 文件名
          "display_alias": "哇爱-旗舰店",
          "shop_name": "哇爱旗舰店"        ← 拼多多后台显示的店铺名
        }

    而 ``PddClient(account=...)`` 只认 ``alias`` 去拼 ``<alias>.json``。
    业务数据里给的是**店铺名**（``哇爱旗舰店``，没有横杠），直接传下去就会
    找 ``哇爱旗舰店.json`` —— 而真实文件叫 ``哇爱-旗舰店.json``，于是报
    ``session file not found``（2026-12-07 踩到）。

    调度店铺账号还有 ``哇爱旗舰店:数据员`` 这种登录名；冒号后是角色，
    Session 仍按店铺登记。需先取冒号前干名再反查（2026-12-09）。

    解析顺序：**别名精确命中 → shop_name / display_alias 反查 → 店铺干名归一化**。
    未登记时也返回 ``normalize_alias(干名)``（例如 ``pdd_哇爱旗舰店``），
    绝不能把 ``店铺:角色`` 原样交给下游拼文件名。
    """
    text = str(query or "").strip()
    if not text:
        return text
    try:
        from ..session.store import AccountStore, normalize_alias

        store = AccountStore()
        probes = _account_alias_probes(text)
        # ① 别名精确命中：直接用（返回**归一化后**的写法，保证日志里看到的是
        #    磁盘上真名，而不是用户随手写的简写）。
        #
        #    先试原串，再试「剥掉渠道后缀 / 子账号干名」。顺序很重要：
        #    ``哇爱旗舰店_拼多多`` 归一化后是 ``pdd_哇爱旗舰店_拼多多``（不存在），
        #    剥掉 ``_拼多多`` 得 ``哇爱旗舰店`` → ``pdd_哇爱旗舰店``（存在）。
        #    2026-12-08 漏了这一步，直接报 session file not found。
        for probe in probes:
            if store.exists(probe):
                if probe != text:
                    logger.info("步骤:账号解析 %r -> 别名 %r（精确命中候选 %r）", text, normalize_alias(probe), probe)
                return normalize_alias(probe)
        # ② 按店铺名 / 显示名反查别名（大小写与空格差异也容忍）。
        #    注意 ``shop_name`` 存的是后台店铺名（``哇爱旗舰店``，没有横杠），
        #    和别名（``pdd_哇爱-旗舰店``）本来就不是一个东西，所以必须反查。
        #
        #    **还要再试一次「剥掉渠道后缀 / 子账号干名」**：飞书「销售店铺」常写成
        #    ``哇爱旗舰店_拼多多``；恩零 账号常写成 ``哇爱旗舰店:数据员``。
        for probe in probes:
            target = probe.replace(" ", "").lower()
            for meta in store.list_accounts():
                for candidate in (meta.alias, meta.display_alias, meta.shop_name):
                    if candidate and candidate.replace(" ", "").lower() == target:
                        logger.info(
                            "步骤:账号解析 %r -> 别名 %r（按 %r 命中）",
                            text,
                            meta.alias,
                            candidate,
                        )
                        return meta.alias
        # ③ 索引里没登记、磁盘也还没有文件：仍返回**归一化店铺干名**。
        #    绝不能把 ``哇爱旗舰店:数据员`` 原样交给 PddClient——旧版
        #    ``normalize_alias`` 会把冒号换成下划线，去找不存在的
        #    ``pdd_哇爱旗舰店_数据员.json``；现在 normalize 已剥角色，这里
        #    再明确用最佳 probe，方便缺文件时走 auto_login 写到正确路径。
        preferred = next(
            (p for p in (
                _strip_channel_suffix(_login_account_shop_stem(text)),
                _login_account_shop_stem(text),
                _strip_channel_suffix(text),
                text,
            ) if str(p or "").strip()),
            text,
        )
        normalized = normalize_alias(preferred)
        if normalized != text:
            logger.info("步骤:账号解析 %r -> 别名 %r（未登记，按店铺干名归一化）", text, normalized)
        return normalized
    except Exception as exc:  # noqa: BLE001 — 解析失败就退回原值，让上层报原始错误
        logger.warning("步骤:账号解析失败（沿用原值 %r）%s: %s", text, type(exc).__name__, exc)
    # 异常路径也尽量剥角色，避免落到错误文件名。
    try:
        from ..session.store import normalize_alias as _norm

        return _norm(text)
    except Exception:  # noqa: BLE001
        return text


def _make_sms_code_provider(phone: str | None):
    """给 ``ensure_login(code_provider=...)`` 造一个「查库取短信验证码」的回调。

    拼多多账号登录的完整链路是**三段**，任一段都可能拦人：

    1. 账号 + 密码
    2. **图形验证码**——在原浏览器人工完成，等待登录态确认；
    3. **短信二次验证**——即本函数负责的那段。

    第 3 段以前是空的（``code_provider=None``），所以登录一旦弹短信就只能等到
    超时，然后报「自动刷新也失败了」。现在接上公共接码 ``taskhub_sms``：
    它轮询 MySQL 里的接码表，只认「点获取验证码之后」收到的新短信，
    默认 10 次 × 6 秒，够覆盖运营商延迟。

    :param phone: 接收验证码的手机号（``PDD_LOGIN_PHONE``）。为空时返回 None——
        没有手机号查库无从谈起，让 ``ensure_login`` 保持原来的「等人手动输」行为。
    :return: 无参回调，返回验证码字符串；取不到返回空串
        （``_apply_sms_verify`` 会按「没拿到」处理，不会把空串填进输入框）。
    """
    target = str(phone or "").strip()
    if not target:
        return None

    def _provider() -> str:
        try:
            from taskhub_sms import wait_sms_code

            code = wait_sms_code(target) or ""
            if code:
                logger.info("步骤:短信接码成功 phone=%s code=****", target[-4:])
            else:
                logger.warning("步骤:短信接码未取到 phone=%s", target[-4:])
            return code
        except Exception as exc:  # noqa: BLE001 — 接码失败不该中断登录流程
            logger.warning("步骤:短信接码异常 %s: %s", type(exc).__name__, exc)
            return ""

    return _provider


def _prepare_client(opts: _SessionOptions, shop: str) -> PddClient:
    """建 client 并加载店铺会话。

    **这里刻意不注入 anti-content。** ``client.apply_anti_content`` 会把
    ``anti-content`` / ``x-visit-time`` / ``referer`` 一起挂成全局请求头，
    而那份 referer（``/goods/list``）只对风控查询类接口有效；挂上去之后
    图片上传（``galerie`` 的签名 / 入口 / 收图三个接口）会被判
    ``48143 非法请求``（2026-12-05 踩到：dry-run 之外的第一次真跑就挂在这）。

    需要 anti-content 的地方各自负责注入并及时清掉：
    - :func:`_resolve_category`：在线下钻类目，用完就清；
    - ``pipeline`` 内部：规格名 / 规格值 / 属性模板 / 运费模板撞频控时，
      ``_refresh_anti`` 现采一份再重试（那会儿图片已经传完了）。
    """
    # Session 别名：payload 显式给的 account 优先；否则拿店铺名去反查别名
    # （店铺名和别名经常不同名，见 :func:`_resolve_account_alias` 的说明）。
    alias = _resolve_account_alias(opts.account or shop)
    cli = PddClient(
        account=alias,
        auto_persist=False,
        session_path=opts.session_path,
    )
    try:
        cli.load_session()
    except (FileNotFoundError, OSError, ValueError) as exc:
        # Session 还没有：默认开启 auto_login 时不在这里硬拦——后面
        # ensure_login 会用 shop_info / 环境变量凭据开浏览器登录，并把
        # Cookie 写到**店铺干名**对应的路径（2026-12-09：以前在这里抛错，
        # 导致「哇爱旗舰店:数据员」永远走不到自动登录）。
        if opts.auto_login:
            logger.warning(
                "步骤:Session 文件尚不存在 alias=%s path=%s（将走自动登录）%s",
                alias,
                cli.session_path,
                exc,
            )
        else:
            available: list[str] = []
            try:
                from ..session.store import AccountStore

                for meta in AccountStore().list_accounts():
                    label = meta.alias
                    if meta.shop_name and meta.shop_name != meta.alias:
                        label += "（店铺名 %s）" % meta.shop_name
                    available.append(label)
            except Exception:  # noqa: BLE001 — 列不出来就只报路径
                pass
            hint = "；已登记的账号：" + "、".join(available) if available else ""
            raise PublishError(
                "店铺「%s」解析出的账号别名是 %r，但读不到它的 Session 文件（%s）。%s\n"
                "修法二选一：\n"
                "  ① 同步浏览器 Cookie：python -m pdd session sync-browser --account \"%s=9222\"\n"
                "  ② 直接用已登记的别名：--account %s"
                % (
                    shop,
                    alias,
                    exc,
                    hint,
                    shop,
                    available[0].split("（")[0] if available else alias,
                )
            ) from exc
    cookies = len(list(cli.session.cookies))
    logger.info("步骤:会话就绪 shop=%s alias=%s Cookie=%d", shop, alias, cookies)

    # ── 浏览器与登录态（顺序：先起浏览器 → 再确认登录 → 没登录才登录）────
    #
    # anti-content 现已由 pdd-anti-content 生成，不再要求 Chrome 常驻；这里保留
    # auto_login 流程是为了自动登录和会话刷新：
    #   ① ``ensure_automation_chrome_cdp`` 拉起带调试端口的浏览器
    #   ② 同步磁盘 Cookie 并运行 ``ensure_login``（账密 / 短信验证码流程）
    #   ③ 登录完成后返回 client，后续接口使用新会话
    # 关掉 ``auto_login`` 就整段跳过（离线调试 / 已有外部浏览器时用）。
    if opts.auto_login:
        launched = _ensure_browser(opts, shop=shop)
        logger.info(
            "步骤:浏览器就绪 cdp=%s 本次新起=%s",
            launched.get("cdp_url") or opts.cdp_url or "(默认)",
            launched.get("launched"),
        )

        # 浏览器起好了，但多半还没有登录态（新 profile 是干净的）。
        # 先把磁盘 Cookie 灌进去，让浏览器和 Session 文件同步。
        synced = _sync_cookies_to_browser(cli, cdp_url=opts.cdp_url)
        logger.info(
            "步骤:浏览器-Cookie 同步 ok=%s 注入=%d url=%s",
            synced.get("ok"),
            synced.get("cookie_count", 0),
            (synced.get("url") or "")[:70],
        )
        if not synced.get("ok"):
            logger.warning(
                "步骤:浏览器未登录（%s），接下来会走登录流程", synced.get("reason") or "未知原因"
            )

        try:
            from ..login import PddLoginError, ensure_login

            # 短信验证码来源：**数据库接码**（``taskhub_sms.wait_sms_code``）。
            #
            # 为什么必须显式传：``ensure_login`` 的 ``code_provider`` 默认 None，
            # 不传的话登录遇到短信二次验证只能干等到超时，最后走人工兜底——
            # 等于「自动登录」只做了一半（2026-12-08 补上）。
            #
            # 只在有手机号时才构造：没手机号无从查库。接码内部自带轮询
            # （默认 10 次 × 6 秒）和「只认点击之后的新短信」时间窗，
            # 所以直接包成同步回调即可。
            _login_phone = opts.login_phone or (os.getenv("PDD_LOGIN_PHONE") or "").strip() or None
            _code_provider = _make_sms_code_provider(_login_phone)

            summary = ensure_login(
                session_path=cli.session_path,
                cdp_url=opts.cdp_url,
                # **不要传 account=alias**：那个参数是「拼多多登录账号名」
                # （手机号 / 登录 ID），不是 session 别名。传错会拿
                # ``pdd_哇爱旗舰店`` 去当账号填进登录表单（2026-12-07 修正）。
                # 不传时 ensure_login 自己读 PDD_LOGIN_ACCOUNT。
                account=opts.login_account,
                password=opts.login_password,
                phone=_login_phone,
                # 图形验证码由 ensure_login 默认的 cloud-code 识别处理；
                # 这里补的是**短信验证码**（二次验证），两者是不同环节。
                code_provider=_code_provider,
                # 浏览器没登录时强制走登录，避免 ``mode=reuse`` 只验证磁盘 Cookie
                # 就跳过浏览器登录；后续浏览器会话刷新仍需要浏览器内登录态。
                force=not synced.get("ok"),
            )
            # ``ensure_login`` 返回 ``{ok, mode, session, cookie_count, token_present, probe}``：
            #   mode=reuse         —— 探针证明磁盘 Session 还有效，什么都没动
            #   mode=browser-login —— 开了浏览器重新登录，**会话文件已被重写**
            mode = str(summary.get("mode") or "")
            fresh = int(summary.get("cookie_count") or 0)
            logger.info(
                "步骤:登录探针 mode=%s ok=%s Cookie=%d->%d",
                mode,
                summary.get("ok", True),
                cookies,
                fresh or cookies,
            )
            # **把「实际用了哪种登录方式」打出来**（2026-12-09 加）。
            #
            # 之前只打 mode / Cookie 数，看不出走的是账号密码还是手机号短信登录——
            # 排查「是不是拿手机号登录了」只能去翻 ``ensure_login`` 的内部结构，
            # 现场看不到。``_apply_password_login`` 和 ``_apply_phone_login``
            # 都把填表细节放在 ``summary["auto"]`` 里：
            #
            #   账号密码：account_filled / password_filled / captcha_solved
            #   短信登录：phone_filled / code_sent / code_filled
            #
            # 这里按关键字判定走的是哪条路，并把选择器与成败一并落日志。
            auto = summary.get("auto") or {}
            if isinstance(auto, dict) and auto:
                if auto.get("account_filled") is not None:
                    route = "账号密码"
                elif auto.get("phone_filled") is not None:
                    route = "手机号短信"
                elif auto.get("qr_clicked") is not None:
                    route = "扫码"
                else:
                    route = "未知"
                logger.info(
                    "步骤:登录方式 route=%s account_filled=%s password_filled=%s "
                    "phone_filled=%s code_filled=%s challenge_rounds=%s sms_required=%s",
                    route,
                    auto.get("account_filled"),
                    auto.get("password_filled"),
                    auto.get("phone_filled"),
                    auto.get("code_filled"),
                    auto.get("challenge_rounds"),
                    (auto.get("sms_verify") or {}).get("sms_required"),
                )
                # 账号没填进去是硬伤：后面必然登录失败，但要等超时才报，
                # 中间那 600 秒看着像「卡住了」。这里提前告警并带上选择器。
                if auto.get("account_filled") is False or auto.get("phone_filled") is False:
                    logger.warning(
                        "步骤:登录表单没填进去 route=%s account_selector=%r "
                        "password_selector=%r phone_selector=%r tab_clicked=%s hint=%s",
                        route,
                        auto.get("account_selector"),
                        auto.get("password_selector"),
                        auto.get("phone_selector"),
                        auto.get("account_tab_clicked"),
                        auto.get("account_tab_hint") or auto.get("hint"),
                    )
            # 浏览器登录过 → **无条件重读**（2026-12-07 修）。
            # 之前只比 Cookie **条数**：而浏览器重登最常见的结果就是「同名 Cookie
            # 换值、条数不变」，于是被判成"没变"，发布继续拿旧票据（43001）。
            # ``ensure_login`` 用的是它自己的 PddClient，新票据只在磁盘上，
            # 不重读这里就永远是旧会话。
            if mode.startswith("browser") or (fresh and fresh != cookies):
                cli.load_session()
                cookies = len(list(cli.session.cookies))
            elif summary.get("probe") is False:
                logger.warning("步骤:登录探针未通过但也未刷新成功，继续尝试")
        except PddLoginError as exc:
            raise PublishError(
                "店铺「%s」的登录态已失效，自动刷新也失败了：%s\n"
                "手工兜底：python -m pdd session sync-browser --account \"%s=9222\""
                % (shop, exc, shop)
            ) from exc
        except Exception as exc:  # noqa: BLE001 — 探针本身出错不该阻断上架
            logger.warning("步骤:登录探针异常（继续用现有 Cookie）%s: %s", type(exc).__name__, exc)

    if not cookies:
        raise PublishError(
            "店铺「%s」没有可用 Cookie（alias=%r，path=%s）。"
            "可自动登录（payload.shop_info.accounts 需有 login_id/password），"
            "或手工同步：python -m pdd session sync-browser --account \"%s=9222\""
            % (shop, alias, cli.session_path, shop)
        )
    return cli
