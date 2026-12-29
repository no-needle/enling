"""飞书开放平台公共包（多项目可复用）。

本仓库不仅服务边界 BI：其它业务也可 `from taskhub_feishu import BitableClient`。
当前暴露：
- FeishuAuth：企业自建应用 tenant_access_token
- BitableClient：多维表单条增删改查 + 列表/批量
- FeishuMediaClient：附件 / file_token 下载
- FeishuWebhookClient：群自定义机器人 Webhook 通知
- FeishuApiError / FeishuWebhookError
"""

from .auth import FeishuApiError, FeishuAuth
from .bitable import BitableClient
from .media import FeishuMediaClient
from .webhook import (
    FeishuWebhookClient,
    FeishuWebhookError,
    notify_text,
    resolve_webhook_url,
)

__all__ = [
    "BitableClient",
    "FeishuApiError",
    "FeishuAuth",
    "FeishuMediaClient",
    "FeishuWebhookClient",
    "FeishuWebhookError",
    "notify_text",
    "resolve_webhook_url",
]
