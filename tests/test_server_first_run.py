"""用真实浏览器验证本机首次初始化，避免手工构造 Origin 掩盖浏览器的隐私策略行为。"""
import os  # 管理员临时口令仅留在测试进程，结束后还原。
import secrets  # 每次生成独立测试口令，禁止使用生产凭据。
import threading  # 初始化服务等待表单提交，浏览器需在另一线程操作。
from queue import Queue  # 在测试内传递一次性地址，不向控制台输出。
from pathlib import Path  # 跳过未安装 Edge 的构建机。
import pytest  # 自动恢复模拟的浏览器与环境变量。
import requests  # 检查不合法来源仍被拒绝。
from playwright.sync_api import sync_playwright  # 由浏览器自行生成表单请求头。
from scripts import server_launch


@pytest.mark.skipif(not Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe").exists(),
                    reason="需要 Windows Edge")
def test_first_run_browser_origin(monkeypatch):
    urls = Queue()
    key = "TASKHUB_ADMIN_PASSWORD"
    monkeypatch.setenv(key, "")
    monkeypatch.setattr(server_launch.webbrowser, "open", urls.put)
    monkeypatch.setattr(server_launch, "print", lambda *args: None, raising=False)
    thread = threading.Thread(target=server_launch._initialize, daemon=True)
    thread.start()
    url = urls.get(timeout=5)
    password = secrets.token_urlsafe(32)
    with requests.Session() as client:
        client.trust_env = False
        for origin in ("null", "https://example.invalid"):
            assert client.post(url, headers={"Origin": origin}, timeout=3).status_code == 403
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.goto(url)
        page.fill("input[name=password]", password)
        with page.expect_response(lambda r: r.request.method == "POST") as result:
            page.click("button")
        assert result.value.status == 200
        browser.close()
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert os.environ.get(key) == password

