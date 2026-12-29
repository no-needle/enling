"""按店铺和员工隔离会话。仅登录时附着统一 Chrome，采集使用 HTTP。"""

import hashlib  # 对店铺与账号生成不可用作登录凭据的缓存文件名。
import re  # 登录按钮文字可能包含空白。
import time  # 单调时钟限制人工验证等待时间。
from datetime import datetime  # 只读取本次发送后的短信。
from pathlib import Path  # 会话文件放在业务目录。
from urllib.parse import urlsplit  # 填写密码前确认登录域名。

from taskhub_browser import ensure_automation_chrome_cdp
from taskhub_core.defaults import resolve_cdp_url
from taskhub_sms import wait_sms_code
from ..client import COLLAB_REFERER
from ..session.import_cookies import cookies_to_session_payload, write_session_payload


def _session_path(shop, login):
    digest = hashlib.sha256(f"{shop}\0{login}".encode()).hexdigest()
    # 首页与分页任务在独立进程内运行，共用设备目录下的店铺会话。
    from taskhub_core.envload import platform_state_dir
    return platform_state_dir("kwaixiaodian") / f"{digest}.kwaixiaodian_session.json"


def _login(account, shop, path):
    # Playwright 附着统一 CDP。在同一 Chrome 内隔离本次登录的 Cookie，
    # 不另启进程或 profile，防止把上一位员工的会话保存给当前账号。
    from playwright.sync_api import Error, sync_playwright

    endpoint = resolve_cdp_url()
    ensure_automation_chrome_cdp(endpoint)
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(endpoint)
        context = browser.new_context()
        try:
            page = context.new_page()
            page.goto(COLLAB_REFERER, wait_until="domcontentloaded", timeout=45000)
            _authenticate(page, account, shop)
            data = cookies_to_session_payload(context.cookies())
            # 通过店铺核对后才覆盖旧缓存，避免登录失败破坏其他账号会话。
            write_session_payload(data, path)
        except Error:
            # Playwright 异常的调用记录可能包含 fill 输入内容，禁止进入任务日志。
            raise RuntimeError("快手登录页面操作失败，请检查员工登录、验证码和店铺页面") from None
        finally:
            context.close()


def _authenticate(page, account, shop):
    # 来自影刀 selectorsV2.xml。保留稳定类名、输入提示和可见文字，避开构建哈希。
    employee = page.locator("div.account-type__item").filter(has_text="我是员工").first
    tab = page.get_by_text("账号登录", exact=True).first
    user = page.locator('input[placeholder="请输入手机号"]').first
    password = page.locator('input[type=password]').first
    menu = page.locator('a[href*="/zones/collaboration/slimCollaborationDetail"] span[class*="linkMenu"]').first
    submitted = sent = selected = switched = False
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        origin = urlsplit(page.url)
        if origin.scheme == "https" and origin.hostname == "syt.kwaixiaodian.com" and menu.is_visible():
            # 影刀未提供店铺切换选择器。共享 Chrome 已登录其他店铺时禁止采错数据。
            if submitted and page.get_by_text(shop, exact=True).first.is_visible():
                return
        if origin.scheme == "https" and origin.hostname == "login.kwaixiaodian.com" and not submitted:
            if not selected and employee.is_visible():
                employee.click()
                selected = True
            elif not switched and tab.is_visible():
                tab.click()
                switched = True
            elif user.is_visible() and password.is_visible():
                user.fill(account["login_id"])
                password.fill(account["password"])
                page.locator("button.kwaishop-login-pc-btn").filter(has_text=re.compile(r"登\s*录")).first.click()
                submitted = True
        # 影刀的验证码控件在 scrolling=no 的 iframe 内。无接码号码时留给操作员完成。
        if submitted and not sent and account.get("phone"):
            frame = page.frame_locator('iframe[scrolling="no"]').first
            send = frame.locator(".input-area .send").filter(has_text="获取验证码").first
            if send.is_visible():
                since = datetime.now()
                send.click()
                sent = True
                code = wait_sms_code(account["phone"], not_before=since, attempts=10, interval_sec=3)
                field = frame.locator('input[placeholder="请输入验证码"]').first
                if code and field.is_visible():
                    field.fill(code)
                    frame.locator("button.sp-button").filter(has_text="确定").first.click()
        page.wait_for_timeout(500)
    raise RuntimeError("快手登录超时，请在自动化 Chrome 完成验证并确认当前店铺名称与任务一致")
