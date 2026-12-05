"""用临时账号目录和模拟的商家接口验证刷新编排；测试只使用虚构凭据。"""

# contextlib：用上下文管理器模拟同一家店的浏览器连接及连接失败。
from contextlib import contextmanager
# unittest.mock：记录飞书读凭据和登录的次数，验证副作用只发生在失效分支。
from unittest.mock import Mock

# pytest：临时目录、参数组合与故障注入。
import pytest
# requests 提供真实 CookieJar；responses 给只读身份接口注入服务端换票响应。
import requests
import responses

from apps import get_job
from apps import pdd_session_refresh as task
from pdd.client import PddClient
from pdd.session import _shop_browser as merchant
from pdd.session._shop_directory import RefreshProblem, ShopDirectory
from pdd.session.store import AccountStore

SHOP = "测试旗舰店"
ALIAS = "测试-旗舰店"


def cookie(value, expiry):
    return {"name": "PASS_ID", "value": value, "domain": ".pinduoduo.com",
            "path": "/", "expires": expiry, "secure": True}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = AccountStore(tmp_path)
    store.write_payload(ALIAS, {"cookies": [cookie("old", 2000000000)], "token": "old"},
                        cdp_url="http://127.0.0.1:9222")
    directory = Mock()
    directory.resolve.return_value = ("accounts", "rec-account", "rec-shop")
    directory.credentials.return_value = ("fixture-user", "fixture-password")
    identity = {"shop": SHOP, "mall_id": "42"}
    monkeypatch.setattr(merchant, "probe_cookies", Mock(return_value=identity))
    monkeypatch.setattr(merchant, "browser_identity", Mock(return_value=identity))
    monkeypatch.setattr(merchant, "browser_snapshot", Mock(return_value=[cookie("old", 2100000000)]))

    @contextmanager
    def browser(*args, **kwargs):
        yield object()

    monkeypatch.setattr(merchant, "bound_browser", browser)
    return store, directory, identity


def test_new_expiry_and_legacy_binding(setup, tmp_path):
    store, directory, _ = setup
    result, alias = task._refresh(SHOP, store, directory)
    assert alias == ALIAS and result["status"] == "refreshed"
    assert result["cookie_count"] == 1 and result["checked_at"] and result["refreshed_at"]
    assert store.get(alias).shop_name == SHOP and store.get(alias).mall_id == "42"
    client = PddClient(account=alias, auto_persist=False)
    client.load_session(store.path_for(alias))
    assert next(iter(client.session.cookies)).expires == 2100000000
    assert next(iter(client.session.cookies)).secure
    directory.credentials.assert_not_called()


@pytest.mark.parametrize("browser_has_login", [True, False])
def test_expired_then_restore_or_login(setup, monkeypatch, browser_has_login):
    store, directory, identity = setup
    merchant.probe_cookies.side_effect = [None, identity]
    merchant.browser_identity.return_value = identity if browser_has_login else None
    # 固定「接码源未配置」：这条用例只验证重登编排，不依赖本机 .env 是否填了 MYSQL_*。
    monkeypatch.setattr(merchant, "sms_source_ready", lambda: False)

    def login(ctx, shop, mall, credentials, *, read_phone, account_record, read_sms):
        assert credentials() == directory.credentials.return_value
        assert account_record == directory.resolve.return_value[1]
        # 接码源没配置时不能给取码回调，否则会先点「获取验证码」发出一条没人用的短信。
        assert read_sms is None
        return identity

    relogin = Mock(side_effect=login)
    monkeypatch.setattr(merchant, "password_login", relogin)
    result, _ = task._refresh(SHOP, store, directory)
    assert result["status"] == ("refreshed" if browser_has_login else "relogged")
    assert directory.credentials.call_count == relogin.call_count == int(not browser_has_login)


def test_configured_sms_source_is_passed_to_login(setup, monkeypatch):
    """接码源就绪时，重登必须拿到取码回调，否则短信挑战只能靠人工。"""
    store, directory, identity = setup
    merchant.probe_cookies.side_effect = [None, identity]
    merchant.browser_identity.return_value = None
    monkeypatch.setattr(merchant, "sms_source_ready", lambda: True)
    seen = {}

    def login(ctx, shop, mall, credentials, *, read_phone, account_record, read_sms):
        seen["read_sms"] = read_sms
        credentials()
        return identity

    monkeypatch.setattr(merchant, "password_login", Mock(side_effect=login))
    result, _ = task._refresh(SHOP, store, directory)
    assert result["status"] == "relogged"
    assert seen["read_sms"] is merchant.read_sms_code


@pytest.mark.parametrize("failure", ["shop_mismatch", "probe_unavailable", "needs_verification",
                                     "candidate_expired", "browser_unavailable"])
def test_failed_candidate_preserves_file(setup, monkeypatch, failure):
    store, directory, identity = setup
    path = store.path_for(ALIAS)
    previous = path.read_bytes()
    merchant.probe_cookies.side_effect = [None, None]
    if failure == "needs_verification":
        merchant.browser_identity.return_value = None
        monkeypatch.setattr(merchant, "password_login", Mock(side_effect=RefreshProblem(failure)))
    elif failure != "candidate_expired":
        merchant.browser_identity.side_effect = RefreshProblem(failure)
    with pytest.raises(RefreshProblem, match=failure):
        task._refresh(SHOP, store, directory)
    assert previous == path.read_bytes()


def test_browser_unavailable_keeps_local_refresh_time(setup):
    store, directory, _ = setup
    previous = store.path_for(ALIAS).read_bytes()
    old_time = store.get(ALIAS).updated_at
    merchant.browser_identity.side_effect = RefreshProblem("browser_unavailable")
    result, _ = task._refresh(SHOP, store, directory)
    assert result["ok"] and result["status"] == "valid_local_only"
    assert result["refreshed_at"] == old_time
    assert previous == store.path_for(ALIAS).read_bytes()


def test_concurrent_refresh_does_not_login_twice(setup):
    store, directory, _ = setup
    with task._refresh_lock(store.path_for(ALIAS).with_suffix(".refresh.lock")):
        with pytest.raises(RefreshProblem, match="refresh_in_progress"):
            task._refresh(SHOP, store, directory)
    directory.credentials.assert_not_called()
    assert task._refresh(SHOP, store, directory)[0]["ok"]


@pytest.mark.parametrize("shop_count,states,expected", [
    (0, [], "shop_not_found"), (2, [], "shop_ambiguous"), (1, [], "account_not_found"),
    (1, ["停用"], "account_disabled"), (1, ["启用","启用"], "account_ambiguous"),
    (1, ["启用","停用"], "ok"),
])
def test_directory_selection(monkeypatch, shop_count, states, expected):
    directory = object.__new__(ShopDirectory)
    def pages(path, **params):
        if not path:
            return [{"name": "销售店铺", "table_id": "shops"}, {"name": "平台账户", "table_id": "accounts"}]
        assert "密码" not in params["field_names"] and '"账号"' not in params["field_names"]
        if path.startswith("/shops"):
            return [{"record_id": "s", "fields": {"店铺名称": SHOP, "渠道": "拼多多"}}] * shop_count
        return [{"record_id": "a", "fields": {"渠道": "拼多多", "账号状态": state,
                "店铺": [{"record_ids": ["s"]}]}} for state in states]

    monkeypatch.setattr(directory, "_pages", pages)
    if expected == "ok":
        assert directory.resolve(SHOP) == ("accounts", "a", "s")
    else:
        with pytest.raises(RefreshProblem, match=expected):
            directory.resolve(SHOP)


def test_alive_and_name_matching():
    """登录态判据 + 店铺名比对。

    2026-12-04 起 `/latitude/queryUserInfo` 已下线（回 40010 未知URL），
    探针换成 janus 的权限接口；店铺名从浏览器 localStorage.pddUser 取，
    username 可能带工作台后缀（实测「哇爱旗舰店 数据板」），所以用前缀匹配。
    """
    assert merchant._is_alive(200, {"success": True, "errorCode": 1000000}) is True
    assert merchant._is_alive(200, {"success": False, "errorCode": 43001}) is False
    assert merchant._is_alive(401, None) is False
    with pytest.raises(RefreshProblem, match="probe_unavailable"):
        merchant._is_alive(503, None)

    assert merchant._name_matches(f"{SHOP} 数据板", SHOP) is True
    assert merchant._name_matches(SHOP, SHOP) is True
    assert merchant._name_matches("别的店", SHOP) is False
    assert merchant._name_matches("", SHOP) is False


def test_registry_and_publish_stop_before_writing(monkeypatch):
    import apps.pdd_publish as publish

    assert get_job("pdd_session_refresh") is task.run
    assert get_job("pdd_publish") is publish.run
    failure = {"ok": False, "shop": SHOP, "status": "needs_verification"}
    monkeypatch.setattr(publish, "_refresh_shop", Mock(return_value=(failure, None)))
    mutate = Mock(side_effect=AssertionError("校验未完成时不允许发布"))
    monkeypatch.setattr(publish, "publish_from_task_params", mutate)
    assert publish.run({"shop": SHOP, "task_params": {"商品标题": "模拟商品"}}) == failure
    mutate.assert_not_called()


@responses.activate
def test_probe_keeps_server_cookie_rotation():
    """探针请求本身可能轮换 PASS_ID：以响应后的 CookieJar 为准写回。"""
    responses.add(
        responses.POST,
        merchant._ALIVE,
        json={"success": True, "errorCode": 1000000, "result": {"roleId": 2}},
        headers={"Set-Cookie": "PASS_ID=rotated; Domain=.pinduoduo.com; Path=/; Secure"},
    )
    state = merchant.probe_cookies([cookie("old", 2100000000)], SHOP, "42")
    assert state["mall_id"] == "42"
    assert [(c["name"], c["value"]) for c in state["cookies"]] == [("PASS_ID", "rotated")]


def test_timeout_does_not_read_credentials(setup):
    store, directory, _ = setup
    old = store.path_for(ALIAS).read_bytes()
    merchant.probe_cookies.side_effect = requests.Timeout()
    with pytest.raises(requests.Timeout):
        task._refresh(SHOP, store, directory)
    assert store.path_for(ALIAS).read_bytes() == old
    directory.credentials.assert_not_called()


def test_pending_challenge_resumes_without_reading_password(monkeypatch):
    page = Mock(url="https://mms.pinduoduo.com/login/")
    page.locator.return_value.count.return_value = 1
    ctx = Mock(pages=[page])
    read = Mock(side_effect=AssertionError("已有验证页面不可再次提交密码"))
    wait = Mock(return_value={"shop": SHOP, "mall_id": "42"})
    monkeypatch.setattr(merchant, "_wait_for_operator", wait)
    assert merchant.password_login(ctx, SHOP, "42", read)["shop"] == SHOP
    ctx.new_page.assert_not_called()
    read.assert_not_called()


def test_credentials_only_read_selected_record(monkeypatch):
    directory = object.__new__(ShopDirectory)
    fields = {"店铺": [{"record_ids": ["s"]}], "账号状态": "启用",
              "渠道": "拼多多", "账号": "fixture", "密码": "fixture-pwd"}
    getter = Mock(return_value={"record": {"fields": fields}})
    monkeypatch.setattr(directory, "_get", getter)
    assert directory.credentials(("accounts", "a", "s")) == ("fixture", "fixture-pwd")
    getter.assert_called_once_with("/accounts/records/a", {})
    fields["账号状态"] = "停用"
    with pytest.raises(RefreshProblem, match="account_binding_changed"):
        directory.credentials(("accounts", "a", "s"))


def test_registered_phone_is_from_same_enabled_account(monkeypatch):
    directory = object.__new__(ShopDirectory)
    fields = {"店铺": [{"record_ids": ["shop"]}], "渠道": "拼多多", "账号状态": "启用",
              "手机号码": " fixture-phone ", "账号": "different-login"}
    getter = Mock(return_value={"record": {"fields": fields}})
    monkeypatch.setattr(directory, "_get", getter)
    selected = ("platform", "account", "shop")
    assert directory._verification_phone(selected) == "fixture-phone"
    getter.assert_called_once_with("/platform/records/account", {})
    del fields["手机号码"]
    assert directory._verification_phone(selected) == ""
    fields["账号状态"] = "停用"
    with pytest.raises(RefreshProblem, match="account_binding_changed"):
        directory._verification_phone(selected)


@pytest.mark.parametrize("host,record,current,fill", [
    ("mms.pinduoduo.com", "this-record", "", True),
    ("mms.pinduoduo.com", "another-record", "", False),
    ("mms.pinduoduo.com", None, "", False),
    ("mms.pinduoduo.com", "this-record", "manual", False),
    ("example.invalid", "this-record", "", False),
])
def test_official_phone_field_scope(host, record, current, fill):
    page = Mock(url=f"https://{host}/login/")
    page.evaluate.return_value = record
    box = page.locator.return_value
    box.count.return_value = 1
    box.is_editable.return_value = True
    box.input_value.return_value = current
    read_phone = Mock(return_value="fixture-phone")
    assert merchant._fill_bound_phone(page, read_phone, "this-record") is fill
    assert read_phone.call_count == int(fill)
    if fill:
        box.fill.assert_called_once_with("fixture-phone", timeout=5000)
    else:
        box.fill.assert_not_called()


def test_auto_sms_stops_when_slider_blocks_send(monkeypatch):
    """发码前弹了滑块：不点「获取验证码」、不去等码（等了也白等）。"""
    page = Mock(url="https://mms.pinduoduo.com/login/")
    code_box, phone_box = Mock(), Mock()
    code_box.count.return_value = 1
    code_box.input_value.return_value = ""
    phone_box.count.return_value = 1
    phone_box.input_value.return_value = "fixture-phone"
    page.locator.side_effect = lambda selector: code_box if "短信验证码" in selector else phone_box
    monkeypatch.delenv("PDD_LOGIN_AUTO_SMS", raising=False)
    monkeypatch.setattr(merchant, "peek_sms_code", Mock(return_value=""))
    monkeypatch.setattr(merchant, "_slider_visible", lambda page: True)
    read = Mock(return_value="654321")

    assert merchant._auto_sms(page, read) is False
    read.assert_not_called()
    page.get_by_text.assert_not_called()


def test_pending_challenge_reports_slider_required(monkeypatch):
    """滑块没拖开时，等待结束要给 slider_required，而不是笼统的 needs_verification。"""
    monkeypatch.setenv("PDD_LOGIN_TIMEOUT_SEC", "1")
    page = Mock(url="https://mms.pinduoduo.com/login/")
    page.is_closed.return_value = False
    page.locator.return_value.count.return_value = 1
    monkeypatch.setattr(merchant, "_fill_bound_phone", lambda *args: False)
    monkeypatch.setattr(merchant, "_auto_sms", Mock(return_value=False))
    monkeypatch.setattr(merchant, "_slider_visible", lambda page: True)
    with pytest.raises(RefreshProblem, match="slider_required"):
        merchant._wait_for_operator(Mock(), page, SHOP, "42", None, "rec-shop", Mock())


def test_auto_sms_uses_existing_db_code_without_sending(monkeypatch):
    """接码表里已有未过期验证码时直接用，不再点「获取验证码」。"""
    page = Mock(url="https://mms.pinduoduo.com/login/")
    code_box, phone_box = Mock(), Mock()
    code_box.count.return_value = 1
    code_box.input_value.return_value = ""
    phone_box.count.return_value = 1
    phone_box.input_value.return_value = "fixture-phone"
    page.locator.side_effect = lambda selector: code_box if "短信验证码" in selector else phone_box
    monkeypatch.delenv("PDD_LOGIN_AUTO_SMS", raising=False)
    monkeypatch.setattr(merchant, "peek_sms_code", Mock(return_value="246810"))
    read = Mock(return_value="654321")

    assert merchant._auto_sms(page, read) is True
    code_box.fill.assert_called_once_with("246810", timeout=5000)
    read.assert_not_called()                       # 没有走「等待新码」那条路
    page.get_by_text.assert_called_once_with("确认", exact=True)


def test_auto_sms_submits_already_typed_code(monkeypatch):
    """页面上已经填了验证码（人工或上一轮）：直接点「确认」，不再发一条短信。"""
    page = Mock(url="https://mms.pinduoduo.com/login/")
    code_box, phone_box = Mock(), Mock()
    code_box.count.return_value = 1
    code_box.input_value.return_value = " 123456 "
    phone_box.count.return_value = 1
    phone_box.input_value.return_value = "fixture-phone"
    page.locator.side_effect = lambda selector: code_box if "短信验证码" in selector else phone_box
    monkeypatch.delenv("PDD_LOGIN_AUTO_SMS", raising=False)
    read = Mock(return_value="654321")

    assert merchant._auto_sms(page, read) is True
    page.get_by_text.assert_called_once_with("确认", exact=True)
    read.assert_not_called()


def test_sms_source_ready_needs_complete_config(monkeypatch):
    """接码源「已配置」的判据：要么有蜂鸟 token，要么 MySQL 四个键齐全。"""
    for name in ("MYSQL_HOST", "MYSQL_USER", "MYSQL_DATABASE", "MYSQL_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    import common.fnyunhao as fnyunhao

    monkeypatch.setattr(fnyunhao, "resolve_token", lambda: "")
    assert merchant.sms_source_ready() is False

    monkeypatch.setenv("MYSQL_HOST", "fixture-host")
    monkeypatch.setenv("MYSQL_USER", "fixture-user")
    monkeypatch.setenv("MYSQL_DATABASE", "fixture-db")
    assert merchant.sms_source_ready() is False       # 密码空仍算没配
    monkeypatch.setenv("MYSQL_PASSWORD", "fixture-pwd")
    assert merchant.sms_source_ready() is True


def test_pick_sms_code_ignores_other_platforms(monkeypatch):
    """同一个接码号会收到别的平台验证码：只认本平台那条，别拿抖店/三千跨境的码去提交。"""
    monkeypatch.delenv("PDD_SMS_KEYWORDS", raising=False)
    rows = [
        {"id": 9, "content": "【三千跨境】您的验证码为：888888，请勿泄露于他人"},
        {"id": 8, "content": "【拼多多】验证码是 180049，您正在验证拼多多管理后台手机号"},
        {"id": 7, "content": "【抖店】验证码355334，用于手机验证码登录"},
    ]
    assert merchant._pick_sms_code(rows) == "180049"
    # 关键字可覆盖成别的写法（比如平台文案改版）
    monkeypatch.setenv("PDD_SMS_KEYWORDS", "三千跨境")
    assert merchant._pick_sms_code(rows) == "888888"
    # 一条都不匹配时返回空串，调用方按「没取到码」处理
    monkeypatch.setenv("PDD_SMS_KEYWORDS", "不存在的平台")
    assert merchant._pick_sms_code(rows) == ""


def test_read_sms_code_polls_until_platform_code(monkeypatch):
    """前两轮只有别的平台的码，第三轮本平台的码入库才算命中。"""
    monkeypatch.setenv("PDD_SMS_POLL_ATTEMPTS", "5")
    monkeypatch.setenv("PDD_SMS_POLL_INTERVAL_SEC", "1")
    monkeypatch.delenv("PDD_SMS_KEYWORDS", raising=False)
    monkeypatch.setattr(merchant, "_mysql_ready", lambda: True)
    monkeypatch.setattr(merchant.time, "sleep", lambda *_: None)
    batches = [
        [{"id": 3, "content": "【阿里云】您的验证码是：724565，您正在进行"}],
        [{"id": 4, "content": "【三千跨境】您的验证码为：888888"}],
        [{"id": 5, "content": "【拼多多】验证码是 246810，您正在验证"}],
    ]
    monkeypatch.setattr(merchant, "_sms_rows", lambda phone, minutes, limit=20: batches.pop(0) if batches else [])
    assert merchant.read_sms_code(" fixture-phone ") == "246810"


def test_read_sms_code_returns_empty_without_sms_source(monkeypatch):
    """MySQL 未配置且没有码时返回空串（调用方退回人工），不抛异常。"""
    for name in ("MYSQL_HOST", "MYSQL_USER", "MYSQL_DATABASE", "MYSQL_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    import common.fnyunhao as fnyunhao

    monkeypatch.setattr(fnyunhao, "resolve_token", lambda: "")
    assert merchant.read_sms_code("fixture-phone") == ""
    assert merchant.read_sms_code("  ") == ""


def test_auto_sms_fills_code_and_confirms(monkeypatch):
    """发码成功后把取到的验证码填进输入框并点「确认」。"""
    page = Mock(url="https://mms.pinduoduo.com/login/")
    code_box, phone_box = Mock(), Mock()
    code_box.count.return_value = 1
    code_box.input_value.return_value = ""
    phone_box.count.return_value = 1
    phone_box.input_value.return_value = " fixture-phone "
    page.locator.side_effect = lambda selector: code_box if "短信验证码" in selector else phone_box
    monkeypatch.delenv("PDD_LOGIN_AUTO_SMS", raising=False)
    read = Mock(return_value="123456")

    assert merchant._auto_sms(page, read) is True
    read.assert_called_once_with("fixture-phone")
    code_box.fill.assert_called_once_with("123456", timeout=5000)
    page.get_by_text.assert_any_call("获取验证码", exact=True)
    page.get_by_text.assert_any_call("确认", exact=True)


def test_auto_sms_disabled_by_env(monkeypatch):
    """PDD_LOGIN_AUTO_SMS=0 时不点按钮、不查接码源，页面完全交回操作人。"""
    monkeypatch.setenv("PDD_LOGIN_AUTO_SMS", "0")
    page = Mock(url="https://mms.pinduoduo.com/login/")
    read = Mock(return_value="123456")
    assert merchant._auto_sms(page, read) is False
    page.locator.assert_not_called()
    read.assert_not_called()


def test_pending_challenge_auto_sms_only_once(monkeypatch):
    """页面一直停在验证页时，取不到码就只尝试一次，随后按超时返回。"""
    monkeypatch.setenv("PDD_LOGIN_TIMEOUT_SEC", "1")
    page = Mock(url="https://mms.pinduoduo.com/login/")
    page.is_closed.return_value = False
    page.locator.return_value.count.return_value = 1
    monkeypatch.setattr(merchant, "_fill_bound_phone", lambda *args: False)
    attempts = []
    monkeypatch.setattr(merchant, "_auto_sms", Mock(side_effect=lambda *a: attempts.append(1) or False))
    with pytest.raises(RefreshProblem, match="needs_verification"):
        merchant._wait_for_operator(Mock(), page, SHOP, "42", None, "rec-shop", Mock())
    assert len(attempts) == 1


def test_auto_sms_submit_then_identity(monkeypatch):
    """补码提交后页面跳走：下一轮身份接口直接确认本店，等待函数返回身份。"""
    monkeypatch.setenv("PDD_LOGIN_TIMEOUT_SEC", "5")
    identity = {"shop": SHOP, "mall_id": "42"}
    page = Mock(url="https://mms.pinduoduo.com/login/")
    page.is_closed.return_value = False
    # 第一次循环：验证页还在；第二次循环：页面已跳走（不再命中验证元素）。
    page.locator.return_value.count.side_effect = [1, 0]
    submitted = Mock(return_value=True)
    monkeypatch.setattr(merchant, "_auto_sms", submitted)
    monkeypatch.setattr(merchant, "browser_identity", Mock(return_value=identity))
    read_sms = Mock(return_value="123456")

    assert merchant._wait_for_operator(Mock(), page, SHOP, "42", None, "rec-shop", read_sms) == identity
    submitted.assert_called_once_with(page, read_sms)

