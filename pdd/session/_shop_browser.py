"""商家后台的身份探测和按店铺登录。

只访问固定的拼多多商家域名。先从服务端识别店铺，再取这个站点的会话；
浏览器、网络或二次验证故障均在写入账号文件之前返回。

短信二次验证的两种走法
----------------------
官方登录页提交账号后常见的第二道挑战是「绑定手机号 + 短信验证码」。它有两种处理方式：

1. **自动**：本机配了接码源（``MYSQL_*`` 短信表或 ``FNYUNHAO_TOKEN``）时，
   :func:`read_sms_code` 会点「获取验证码」→ 从接码表取**本平台**的 6 位数字（按
   ``PDD_SMS_KEYWORDS`` 过滤，避免同一号码上别的平台验证码）→ 填码 → 点「确认」。
   配置缺失时这一步直接跳过，不发短信、不改页面，交回操作人。
2. **人工**：操作人在已经打开的官方页面里自己发码、填码。任务只负责等待，
   等到了身份接口返回本店即写入会话；超时则保留页面供下一轮继续。

两条路都要求「服务端身份接口确认是本店」才落盘，避免把别的店铺或半登录态写进本地。
"""

# contextlib：保证 Playwright 和只读 HTTP 客户端退出时释放本次连接。
from contextlib import contextmanager
# json：解析浏览器 localStorage 里的 pddUser（取当前登录店铺名）。
import json
# os、time：读取人工验证等待时间，用单调时钟限制本次等待。
import os
# re：把 PDD_SMS_KEYWORDS 里的中英文逗号/空白拆成识别词。
import re
import time
# urllib.parse：验证店铺登记的本机调试地址以及登录表单所在的 HTTPS 源。
from urllib.parse import urlsplit

# requests：用独立 Cookie 罐复核磁盘及浏览器候选数据，不触发业务客户端自动落盘。
import requests
# playwright：使用登记的浏览器上下文和官方登录表单，二次验证留在原页面完成。
from playwright.sync_api import Error as BrowserError, sync_playwright

from common.browser import ChromeLaunchError, automation_user_data_dir, ensure_chrome_cdp
from common.runlog import get_logger
from pdd.login import DEFAULT_HOME_URL, DEFAULT_LOGIN_URL, SESSION_EXPIRED_CODES
from ._shop_directory import RefreshProblem

_ORIGIN = "https://mms.pinduoduo.com"
# 登录态探针（只读）：查当前登录用户的权限清单。
# 为什么换掉旧的 ``/latitude/queryUserInfo``：2026-12-04 实测它已下线，
# 无论带不带 Cookie 都回 ``40010 未知URL``，导致「按店铺刷新」全部判成
# probe_unavailable、永远不会走到重新登录。这个 janus 接口登录后返回
# ``{"success":true,"errorCode":1000000,"result":{"permissionList":[...]}}``，
# 未登录时回 43001/401，正好用来回答「活着 / 掉线」。
_ALIVE = _ORIGIN + "/janus/api/user/queryUserPermissionByUserId"
# 店铺名：queryUserInfo 下线后服务端没有直接回店铺名的只读接口，
# 改读商家后台自己写进 localStorage 的 pddUser，形如
# ``{"username":"哇爱旗舰店 数据板","bindtel":"191****5345"}``。
_USER_KEY = "pddUser"

# 官方登录页上的短信挑战元素：按 placeholder 文案定位，比 class 名稳定。
_SMS_CODE_INPUT = 'input[placeholder*="短信验证码"]'
_SMS_PHONE_INPUT = 'input[placeholder*="绑定手机号"]'
_ANY_CODE_INPUT = 'input[placeholder*="验证码"]'


def _is_alive(status, body):
    """这个 Cookie / 这个浏览器上下文还有没有登录态。

    只回答真/假：``False`` 表示「确定掉线」（上层据此去登录），
    网络或响应结构异常才抛 ``probe_unavailable``——两者混在一起会让
    「网络抖一下」变成「无脑重登」，反而把还能用的会话刷没。
    """
    if status == 401:
        return False
    if status != 200 or not isinstance(body, dict):
        raise RefreshProblem("probe_unavailable")
    # 新接口用 camelCase 的 errorCode，老接口是 error_code，两个都认。
    code = body.get("errorCode", body.get("error_code"))
    if str(code) in {str(c) for c in SESSION_EXPIRED_CODES}:
        return False
    return body.get("success") is True


def _browser_username(ctx):
    """从任意 mms 页面的 localStorage 取当前登录店铺名；读不到返回 ``""``。

    为什么读 localStorage：``/latitude/queryUserInfo`` 下线后，服务端已经没有
    「回当前店铺名」的只读接口；而商家后台自己会把 ``pddUser`` 写进 localStorage
    （实测 ``{"username":"哇爱旗舰店 数据板","bindtel":"191****5345"}``）。
    """
    page = next((p for p in ctx.pages if "mms.pinduoduo.com" in (p.url or "")), None)
    if page is None:
        return ""
    try:
        raw = page.evaluate(f"localStorage.getItem({_USER_KEY!r})")
        data = json.loads(raw) if raw else {}
    except (BrowserError, ValueError, TypeError):
        return ""
    name = data.get("username") if isinstance(data, dict) else ""
    return str(name or "").strip()


def _name_matches(full, shop):
    """``哇爱旗舰店 数据板`` 与飞书店铺名 ``哇爱旗舰店`` 视为同一家店。

    用「以飞书店铺名开头」而不是全等：localStorage 里的 username 可能带
    角色/工作台后缀（实测带「数据板」），全等会永远不匹配。
    """
    full = str(full or "").strip()
    shop = str(shop or "").strip()
    if not full or not shop:
        return False
    return full == shop or full.startswith(shop)


def _scoped(cookies):
    # 只保存商家站点实际匹配的域，避免采集同一浏览器中其他站点的数据。
    return [c for c in cookies if c.get("domain", "").lstrip(".").lower()
            in {"pinduoduo.com", "mms.pinduoduo.com"} and c.get("name") and c.get("value")]


def probe_cookies(cookies, shop, mall_id):
    """用独立 HTTP 客户端确认磁盘里的 Cookie 还有没有登录态。

    店铺名在这一侧**不比对**：服务端已无接口能回店铺名（见 ``_ALIVE`` 注释），
    身份比对统一交给 ``browser_identity`` 读浏览器 ``localStorage.pddUser``。
    返回 ``{"shop", "mall_id"}`` 表示「活着」，``None`` 表示「掉线」。
    """
    with requests.Session() as client:
        for c in _scoped(cookies):
            expiry = c.get("expires")
            client.cookies.set(c["name"], c["value"], domain=c["domain"], path=c.get("path") or "/",
                               secure=bool(c.get("secure")),
                               expires=int(expiry) if isinstance(expiry, (int, float)) and expiry > 0 else None)
        if not any(c.name == "PASS_ID" and not c.is_expired() for c in client.cookies):
            return None
        try:
            response = client.post(_ALIVE, json={}, headers={"Referer": DEFAULT_HOME_URL},
                                   allow_redirects=False, timeout=12)
        except requests.RequestException as exc:
            raise RefreshProblem("probe_unavailable") from exc
        try:
            body = response.json()
        except ValueError:
            body = None
        if not _is_alive(response.status_code, body):
            return None
        state = {"shop": shop, "mall_id": mall_id}
        if "Set-Cookie" in response.headers:
            # 探测本身也可能轮换或撤销 Cookie。以请求后的 CookieJar 为准，
            # 同键保留浏览器的 sameSite 等属性，避免把已被轮换的票据写回去。
            previous = {(c["name"], c["domain"], c.get("path", "/")): c for c in _scoped(cookies)}
            latest = []
            for item in client.cookies:
                if item.is_expired():
                    continue
                old = previous.get((item.name, item.domain, item.path), {})
                latest.append({**old, "name": item.name, "value": item.value,
                               "domain": item.domain, "path": item.path, "secure": item.secure,
                               "expires": item.expires if item.expires is not None else -1})
            state["cookies"] = _scoped(latest)
        return state


@contextmanager
def bound_browser(cdp, *, launch):
    url = urlsplit(cdp)
    if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or not url.port or url.username or url.password or url.path not in {"", "/"}
            or url.query or url.fragment):
        raise RefreshProblem("invalid_browser_binding")
    with sync_playwright() as pw:
        try:
            ensure_chrome_cdp(cdp, auto_launch=launch, prefer_default_profile=False,
                              user_data_dir=automation_user_data_dir(), wait_sec=12)
            browser = pw.chromium.connect_over_cdp(cdp, timeout=8000)
        except (BrowserError, ChromeLaunchError, OSError) as exc:
            raise RefreshProblem("browser_unavailable") from exc
        if len(browser.contexts) != 1:
            raise RefreshProblem("browser_context_ambiguous")
        # 退出 Playwright 仅断开本次附着；保留原窗口供操作人处理验证。
        yield browser.contexts[0]


def browser_identity(ctx, shop, mall_id):
    """确认浏览器里登录的是不是目标店铺；``None`` 表示「浏览器没登录」。

    两步：
    1. 打 ``_ALIVE`` 判活——登录态没了直接 None，交给上层去走登录页；
    2. 读 ``localStorage.pddUser`` 取店名做前缀比对，不一致抛 ``shop_mismatch``
       （防止把 A 店的 Cookie 写进 B 店的会话文件）。

    ``localStorage`` 读不到（刚登录/清过缓存）时只做第 1 步：登录态确实有效，
    但拿不到店名，此时不阻断——``_refresh`` 的 ``_binding`` 已保证一个 CDP
    端口只对应一个账号。
    """
    try:
        response = ctx.request.post(_ALIVE, data={}, headers={"Referer": DEFAULT_HOME_URL},
                                    max_redirects=0, timeout=12000)
    except BrowserError as exc:
        raise RefreshProblem("probe_unavailable") from exc
    try:
        try:
            body = response.json()
        except ValueError:
            body = None
        if not _is_alive(response.status, body):
            return None
    finally:
        response.dispose()

    name = _browser_username(ctx)
    if name and not _name_matches(name, shop):
        raise RefreshProblem("shop_mismatch")
    return {"shop": shop, "mall_id": mall_id}


def browser_snapshot(ctx):
    cookies = _scoped(ctx.cookies([DEFAULT_HOME_URL, _ALIVE, DEFAULT_LOGIN_URL]))
    if not any(c["name"] == "PASS_ID" for c in cookies):
        raise RefreshProblem("incomplete_browser_session")
    return cookies


def _official_login(page):
    u = urlsplit(page.url)
    return u.scheme == "https" and u.netloc == "mms.pinduoduo.com" and u.path.rstrip("/") == "/login"


def password_login(ctx, shop, mall_id, read_credentials, *, read_phone=None, account_record=None,
                   read_sms=None):
    # 新页面独立于已开业务页；超时保留验证页，后续调用先探测已完成的登录。
    page = next((p for p in ctx.pages if _official_login(p)), None)
    if page is None:
        page = ctx.new_page()
        page.goto(DEFAULT_LOGIN_URL, wait_until="domcontentloaded", timeout=20000)
    if not _official_login(page):
        raise RefreshProblem("unexpected_login_page")
    challenge = page.locator(_ANY_CODE_INPUT + ':visible, ' + _SMS_PHONE_INPUT + ':visible')
    if challenge.count():
        return _wait_for_operator(ctx, page, shop, mall_id, read_phone, account_record, read_sms)
    tab = page.get_by_text("账号登录", exact=True).first
    account_box = page.locator('input[placeholder*="账号"],input[placeholder*="手机号"]').first
    password_box = page.locator('input[type="password"]').first
    # React 首屏先挂空壳。等待可交互的账号页签，避免把尚未渲染误报为改版。
    if not password_box.is_visible():
        tab.click(timeout=12000)
        password_box.wait_for(state="visible", timeout=8000)
    if not account_box.is_visible() or not password_box.is_visible() or not _official_login(page):
        raise RefreshProblem("login_form_unavailable")
    account, password = read_credentials()
    account_box.fill(account, timeout=5000)
    if not _official_login(page):
        raise RefreshProblem("unexpected_login_page")
    password_box.fill(password, timeout=5000)
    del account, password
    # 只记录发起本次登录的飞书记录 ID，供刷新重试识别同一个标签页。
    # 手机号、密码、验证码都不进入页面存储。
    if account_record and _official_login(page):
        page.evaluate("(id) => sessionStorage.setItem('waai.pdd.loginRecord', id)", account_record)
    page.get_by_text("登录", exact=True).last.click(timeout=5000)
    get_logger("pdd_session_refresh").info("步骤:已提交账号登录，等待官方页面确认。")
    return _wait_for_operator(ctx, page, shop, mall_id, read_phone, account_record, read_sms)


def _fill_bound_phone(page, read_phone, account_record):
    """仅在本店发起的官方短信验证页预填空的绑定手机号，发送短信由操作人触发。"""
    if not read_phone or not account_record or not _official_login(page):
        return False
    phone_box = page.locator('input[placeholder*="绑定手机号"]:visible')
    if phone_box.count() != 1 or not phone_box.is_editable() or phone_box.input_value().strip():
        return False
    if page.evaluate("() => sessionStorage.getItem('waai.pdd.loginRecord')") != account_record:
        return False
    phone = read_phone()
    # 飞书读取期间页面可能已导航，或操作人已经手动填写。
    if phone and _official_login(page) and phone_box.count() == 1 and not phone_box.input_value().strip():
        if page.evaluate("() => sessionStorage.getItem('waai.pdd.loginRecord')") == account_record:
            phone_box.fill(phone, timeout=5000)
    return True


def _mysql_ready():
    """接码 MySQL 四键是否齐（密码空也算没配）。"""
    return bool(
        (os.getenv("MYSQL_HOST") or "").strip()
        and (os.getenv("MYSQL_USER") or "").strip()
        and (os.getenv("MYSQL_DATABASE") or "").strip()
        and (os.getenv("MYSQL_PASSWORD") or "").strip()
    )


def sms_source_ready():
    """接码源是否已配置（不联网、不发短信、不发请求）。

    只做「配置存在性」判断，用来决定**要不要**点「获取验证码」：
    没配接码源却先发码，会给绑定手机号发一条没人用的短信。
    """
    if _mysql_ready():
        return True
    try:
        from common.fnyunhao import resolve_token

        return bool((resolve_token() or "").strip())
    except Exception:  # noqa: BLE001 — 依赖缺失/未配置都只是这个源不可用
        return False


def _sms_keywords():
    """本平台短信的识别词（默认「拼多多」），用 ``PDD_SMS_KEYWORDS`` 覆盖。

    为什么必须过滤：一个接码手机号上会同时收到抖店/阿里云/三千跨境等验证码，
    表里最新一条不一定是我们的。抓错码去提交，轻则白费一次登录，重则把码用掉。
    """
    raw = (os.getenv("PDD_SMS_KEYWORDS") or "拼多多").strip()
    words = [w for w in re.split(r"[,，\s]+", raw) if w]
    return words or ["拼多多"]


def _sms_rows(phone, minutes, limit=20):
    """查接码表里该号码最近 N 分钟的短信行（按时间倒序），失败返回空列表。

    直接读表而不只用 ``fetch_latest_sms_row``：那条公共能力只回**最新一条**，
    当最新一条是别的平台的验证码时，我们还得往下看几条才能找到自己的。
    """
    mobile = (phone or "").strip()
    if not mobile:
        return []
    try:
        from datetime import datetime, timedelta

        from common.db import MysqlClient
        from common.sms import DEFAULT_SMS_TABLE
    except Exception:  # noqa: BLE001 — 依赖缺失按「取不到」处理
        return []
    table = (os.getenv("SMS_TABLE") or DEFAULT_SMS_TABLE).strip() or DEFAULT_SMS_TABLE
    since = (datetime.now() - timedelta(minutes=max(0.5, float(minutes)))).strftime("%Y-%m-%d %H:%M:%S")
    try:
        rows = MysqlClient().query(
            table=table,
            fields="id, phone, content, created_at",
            where="phone = %s AND created_at > %s",
            params=(mobile, since),
            limit=int(limit),
        )
    except Exception:  # noqa: BLE001 — 未配置/掉线都按「这一轮没有码」
        return []
    return sorted(rows or [], key=lambda r: str(r.get("created_at") or ""), reverse=True)


def _pick_sms_code(rows):
    """从候选短信里挑出本平台的验证码（新→旧），没有就返回空串。"""
    try:
        from common.sms import extract_sms_code
    except Exception:  # noqa: BLE001
        return ""
    words = _sms_keywords()
    for row in rows or []:
        content = str(row.get("content") or "")
        if not any(word in content for word in words):
            continue
        code = str(extract_sms_code(content) or "").strip()
        if code:
            return code
    return ""


def read_sms_code(phone):
    """轮询接码表，取一条**本平台**的短信验证码；取不到返回空串（调用方退回人工）。

    轮询窗口由 ``PDD_SMS_POLL_ATTEMPTS`` × ``PDD_SMS_POLL_INTERVAL_SEC``（默认 30×6 秒）控制。
    不用 ``common.sms.wait_sms_code`` 的整包实现，是因为它只抽「最新一条」，
    无法排除同一号码上别的平台的验证码；抽码本身仍复用 ``common.sms.extract_sms_code``。

    :param phone: 飞书「平台账户」登记的绑定手机号，只用于查询，不写日志。
    """
    mobile = (phone or "").strip()
    if not mobile:
        return ""
    attempts = max(1, int(os.getenv("PDD_SMS_POLL_ATTEMPTS") or 30))
    interval = max(1.0, float(os.getenv("PDD_SMS_POLL_INTERVAL_SEC") or 6))
    if _mysql_ready():
        for attempt in range(attempts):
            code = _pick_sms_code(_sms_rows(mobile, minutes=3))
            if code:
                get_logger("pdd_session_refresh").info("步骤:接码命中 source=mysql attempt=%s", attempt + 1)
                return code
            if attempt + 1 < attempts:
                time.sleep(interval)
        return ""
    # 只配了蜂鸟 token：退到 HTTP 接码。它只回「最新一条」，无法按关键字过滤，
    # 所以只在没有 MySQL 时才用，并且抽不到码就按失败处理。
    try:
        from common.fnyunhao import wait_sms_code as fetch_fnyunhao
    except Exception:  # noqa: BLE001
        return ""
    try:
        code = str(fetch_fnyunhao(mobile, attempts=attempts, interval_sec=interval) or "").strip()
    except Exception:  # noqa: BLE001 — Token 失效/查询失败都退回人工
        return ""
    if code:
        get_logger("pdd_session_refresh").info("步骤:接码命中 source=fnyunhao")
    return code


def peek_sms_code(phone):
    """查「最近几分钟内已经入库」的本平台验证码，不轮询、不发码。

    为什么要它：发码通常 60 秒内只能点一次，而接码表由外部入库任务写，
    偶尔整批延迟。如果上一轮已经把码发出去、只是等待窗口先超时，
    这一轮直接用表里那条码就能登进去，不必再发一条、也不浪费发码额度。
    窗口用 ``PDD_SMS_CODE_TTL_SEC``（默认 540 秒，拼多多验证码有效 10 分钟）。
    """
    mobile = (phone or "").strip()
    if not mobile:
        return ""
    try:
        ttl = max(60.0, float(os.getenv("PDD_SMS_CODE_TTL_SEC") or 540))
    except ValueError:
        ttl = 540.0
    return _pick_sms_code(_sms_rows(mobile, minutes=ttl / 60.0))


def _slider_visible(page):
    """页面上是否弹出了「请向右滑块完成拼图」的风控滑块。

    2026-12-04 实测：点「获取验证码」次数多之后，拼多多会在发码前弹滑块；
    此时短信根本没发出去，接码表里永远等不到码。
    """
    from ._slider import slider_visible

    return slider_visible(page)


def _auto_pass_slider(page):
    """自动过拼多多滑块（``common.captcha`` 单背景图找缺口 + 拟人拖动）。

    放在这里而不是 ``pdd/login.py``：滑块只在「按店铺刷新会话」这条链路上出现，
    而那条链路的页面操作都在本模块。实现见 ``pdd/session/_slider.py``。
    """
    from ._slider import solve_slider

    outcome = solve_slider(page)
    get_logger("pdd_session_refresh").info(
        "步骤:自动过滑块 ok=%s dx=%s attempt=%s",
        outcome.get("ok"),
        outcome.get("dx"),
        outcome.get("attempt"),
    )
    return outcome


def _auto_sms(page, read_sms):
    """自动完成「取码 → 填码 → 确认」；返回是否已提交。

    取码顺序：先看接码表里最近 9 分钟是否已有码（``peek_sms_code``，不发短信），
    没有才点「获取验证码」再轮询 ``read_sms``。

    只在以下条件同时成立时动手，任何一条不满足都原样交回操作人：
    - 页面上有且只有一个可见的短信验证码输入框与绑定手机号输入框；
    - 绑定手机号已经被填好（值来自飞书同一启用记录，见 ``_fill_bound_phone``）；
    - 当前页面仍是官方登录页；
    - 环境变量 ``PDD_LOGIN_AUTO_SMS`` 没有被显式关掉。
    """
    if (os.getenv("PDD_LOGIN_AUTO_SMS") or "1").strip().lower() in {"0", "false", "off"}:
        return False
    if read_sms is None or not _official_login(page):
        return False
    code_box = page.locator(_SMS_CODE_INPUT + ":visible")
    phone_box = page.locator(_SMS_PHONE_INPUT + ":visible")
    try:
        if code_box.count() != 1 or phone_box.count() != 1:
            return False
        phone = phone_box.input_value().strip()
        typed = code_box.input_value().strip()
    except BrowserError:
        return False
    if not phone:
        return False
    if typed:
        # 页面上已经有验证码（操作人手填，或上一轮已填入）：直接提交，不重复发码。
        try:
            page.get_by_text("确认", exact=True).first.click(timeout=5000)
        except BrowserError:
            return False
        get_logger("pdd_session_refresh").info("步骤:已提交页面上已填写的短信验证码")
        return True
    # 先看接码表里有没有「刚发过、还没用过」的码；有就直接用，省一次发码额度。
    code = peek_sms_code(phone)
    if code:
        get_logger("pdd_session_refresh").info("步骤:接码表已有未过期验证码，直接填码")
    else:
        if _slider_visible(page):
            # 已经弹着滑块：这时点按钮只会被拦，短信根本发不出去。
            # 先尝试自动过（common.captcha 单背景图找缺口 + 拟人拖动），
            # 过不去才交回操作人——以前这里是直接 return False。
            outcome = _auto_pass_slider(page)
            if not outcome.get("ok"):
                get_logger("pdd_session_refresh").warning(
                    "状态:slider_required 自动过滑块失败（%s），需要人工拖动",
                    outcome.get("reason") or "-",
                )
                return False
        try:
            page.get_by_text("获取验证码", exact=True).first.click(timeout=5000)
        except BrowserError:
            # 已在倒计时或按钮不可点：说明本轮已经发过码，别再发一条，交给操作人。
            return False
        try:
            page.wait_for_timeout(1500)
        except BrowserError:
            pass
        if _slider_visible(page):
            # 点完按钮才弹滑块：先自动过，过了再补点一次「获取验证码」。
            outcome = _auto_pass_slider(page)
            if not outcome.get("ok"):
                get_logger("pdd_session_refresh").warning(
                    "状态:slider_required 发码被滑块拦住（自动通过失败：%s）",
                    outcome.get("reason") or "-",
                )
                return False
            try:
                page.get_by_text("获取验证码", exact=True).first.click(timeout=5000)
                page.wait_for_timeout(1500)
            except BrowserError:
                return False
        code = read_sms(phone)
    if not code:
        return False
    try:
        code_box.fill(code, timeout=5000)
        page.get_by_text("确认", exact=True).first.click(timeout=5000)
    except BrowserError:
        return False
    get_logger("pdd_session_refresh").info("步骤:已自动提交短信验证码")
    return True


def _wait_for_operator(ctx, page, shop, mall_id, read_phone=None, account_record=None,
                       read_sms=None):
    """短信、图形验证先尝试自动补码，拿不到再由操作人在官方页面完成。

    已有验证页面可在下一轮继续：本函数不关闭页面，也不重填密码。

    自动补码的次数上限是 ``PDD_SMS_ATTEMPTS``（默认 2）：
    提交一次码后正常会跳走；如果 30 秒后页面还停在验证态，说明码错了或已过期，
    这时才允许再发一条短信。取不到码（接码源没配置/这次没收到）则不再重发，
    避免给绑定号狂发短信。
    """
    timeout_sec = max(1, float(os.getenv("PDD_LOGIN_TIMEOUT_SEC") or 120))
    max_sms = max(0, int(os.getenv("PDD_SMS_ATTEMPTS") or 2))
    deadline = time.monotonic() + timeout_sec
    announced = False
    phone_checked = False
    sms_attempts = 0
    next_sms_at = 0.0
    slider_seen = False
    while time.monotonic() < deadline:
        if page.is_closed():
            # 扫码/验证后平台也可能关闭当前页，此时仍可从绑定的浏览器确认身份。
            identity = browser_identity(ctx, shop, mall_id)
            if identity:
                return identity
            break
        # 官网页面明确在等人时不轮询远端，避免一次网络超时掩盖等待状态。
        if page.locator(_ANY_CODE_INPUT + ':visible, ' + _SMS_PHONE_INPUT + ':visible').count():
            if not phone_checked:
                phone_checked = _fill_bound_phone(page, read_phone, account_record)
            if sms_attempts < max_sms and time.monotonic() >= next_sms_at:
                sms_attempts += 1
                if _auto_sms(page, read_sms):
                    # 发码与接收都有延迟，给本次等待一个新的窗口。
                    deadline = max(deadline, time.monotonic() + timeout_sec)
                    next_sms_at = time.monotonic() + 30
                    continue
                # 取不到码或按钮不可点：把次数用完，交给操作人。
                sms_attempts = max_sms
                slider_seen = slider_seen or _slider_visible(page)
            if not announced:
                get_logger("pdd_session_refresh").info("状态:needs_verification 请在拼多多官方页面完成验证。")
                announced = True
            time.sleep(2)
            continue
        identity = browser_identity(ctx, shop, mall_id)
        if identity:
            return identity
        time.sleep(5)
    # 滑块拦着时给个明确状态：操作人拖一下就能继续，别让它看起来像「登录失败」。
    raise RefreshProblem("slider_required" if slider_seen else "needs_verification")

