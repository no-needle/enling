"""隔离源码调用并检查飞书错误输出，所有外部请求均使用测试替身。"""
import os  # 核对任务退出后进程变量是否还原。
import traceback  # 检查完整异常链，避免只处理最外层文案。
from unittest.mock import Mock  # 模拟飞书错误响应。

import pytest  # 参数化覆盖正常退出与异常退出。
import requests  # 使用客户端实际捕获的连接异常类型。

from taskhub_core import runlog
from taskhub_feishu.webhook import FeishuWebhookClient, FeishuWebhookError
from taskhub_sdk import local


@pytest.mark.parametrize("failure", ["network", "invalid", "business", "http"])
def test_webhook_redacts_error(monkeypatch, failure):
    marker = "synthetic-private-path"
    def send(*args, **kwargs):
        if failure == "network":
            raise requests.ConnectionError(marker)
        response = Mock(status_code=500 if failure == "http" else 200, text=marker)
        if failure == "invalid":
            response.json.side_effect = ValueError(marker)
        response.json.return_value = {"code": 12, "msg": marker}
        return response

    monkeypatch.setattr(requests, "post", send)
    with pytest.raises(FeishuWebhookError) as error:
        FeishuWebhookClient(url="https://example.invalid/" + marker).send_text("test")
    assert marker not in "".join(traceback.format_exception(error.value))
    assert not error.value.body


def test_source_restores_config_and_log(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.setenv("APP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("DEMO_TARGET", "outer")
    monkeypatch.delenv("ONLY_FIRST", raising=False)
    monkeypatch.setattr(local, "_signed", lambda key: False)
    monkeypatch.setattr(local, "ensure_builtin_jobs_loaded", lambda: None)
    folder = tmp_path / "config" / "pdd"
    folder.mkdir(parents=True)
    (folder / ".env").write_text("DEMO_TARGET=first\nONLY_FIRST=yes\n", encoding="utf8")
    # 没有清单的回调不能通过调度消息请求 pdd 目录，宿主和原日志均保持原状。
    outer = runlog.current_log_path()
    callback = Mock()
    monkeypatch.setattr(local.source, "run_job", callback)
    with pytest.raises(local.JobRegistryError):
        local._run_source("demo", {"fail": True}, ["pdd"])
    callback.assert_not_called()
    assert "ONLY_FIRST" not in os.environ and os.getenv("DEMO_TARGET") == "outer"
    assert runlog.current_log_path() == outer


def test_manifest_path_without_platform_registration(tmp_path):
    """新平台会话按清单定位，越出设备目录的配置必须被拒绝。"""
    from taskhub_core.envload import _manifest_path
    assert _manifest_path(tmp_path, "runtime/custom/session.json") == tmp_path / "runtime/custom/session.json"
    with pytest.raises(ValueError):
        _manifest_path(tmp_path, "../other/session.json")


def test_preserve_unrelated_environment_write(monkeypatch):
    """其他线程在应用运行期间写入的配置不能被任务清理逻辑删除。"""
    from threading import Thread  # 模拟独立服务并行刷新自身配置。
    monkeypatch.setenv("OTHER_SERVICE_TEST", "old")
    def refresh():
        os.environ["OTHER_SERVICE_TEST"] = "new"
    with runlog._source_scope():
        thread = Thread(target=refresh)
        thread.start()
        thread.join()
    assert os.environ["OTHER_SERVICE_TEST"] == "new"
