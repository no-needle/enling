"""先用缓存会话采集。认证失败时仅重登一次，网络故障不会触发重复发码。"""

import os  # 从快手业务环境读取请求超时。
import requests  # 识别 HTTP 登录失效。

from ..client import KwaixiaodianClient, PhotoListError
from ..browser.auth import _login, _session_path
from .video import _collect_day


def _fetch(info, days, log):
    accounts = [a for a in info["accounts"] if a.get("enabled")]
    if len(accounts) != 1:
        raise ValueError("请选择一个启用的快手员工账号")
    # 店铺管理的 login_id 是手机号，只有账号栏填手机号时也能登录。
    account = dict(accounts[0])
    account["login_id"] = account.get("login_id") or account.get("account_name")
    if not account.get("phone") and str(account["login_id"]).isdigit():
        account["phone"] = account["login_id"]
    if not account.get("login_id") or not account.get("password"):
        raise ValueError("请在店铺管理配置快手登录账号和密码")
    path = _session_path(info["shop_key"] + ":" + info["name"], account["login_id"])
    refreshed = False
    client = KwaixiaodianClient(timeout=float(os.getenv("KWAI_REQUEST_TIMEOUT", "30")))
    try:
        if not path.is_file():
            log.info("步骤:首次登录快手生意通")
            _login(account, info["name"], path)
            refreshed = True
        client.load_session(path)
        for day in days:
            log.info("步骤:采集合作短视频 日期=%s", day)
            try:
                rows = _collect_day(client, day)
            except (PhotoListError, requests.HTTPError, requests.JSONDecodeError) as exc:
                if refreshed or (isinstance(exc, requests.HTTPError) and exc.response.status_code not in (401, 403)):
                    raise
                log.info("步骤:刷新快手会话后重查当日数据")
                _login(account, info["name"], path)
                refreshed = True
                client.load_session(path)
                rows = _collect_day(client, day)
            log.info("步骤:已校验合作视频 日期=%s 数量=%d", day, len(rows))
            yield day, rows
    finally:
        client.session.close()
