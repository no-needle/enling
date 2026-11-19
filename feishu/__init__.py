"""飞书开放平台公共包（多项目可复用）。

本仓库不仅服务边界 BI：其它业务也可 `from feishu import BitableClient`。
当前暴露：
- FeishuAuth：企业自建应用 tenant_access_token
- BitableClient：多维表单条增删改查 + 列表/批量
- FeishuApiError：业务错误
"""

from .auth import FeishuApiError, FeishuAuth
from .bitable import BitableClient

__all__ = ["BitableClient", "FeishuApiError", "FeishuAuth"]
