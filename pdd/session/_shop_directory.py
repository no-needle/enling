"""按销售店铺记录定位拼多多平台账户。

飞书「服务器」表的账号和密码是查找引用，不能按列表位置配对。
先只读取店名、渠道、关联记录 ID 和启用状态，重登时再定点取凭据。
"""

# json：飞书列表接口用 JSON 数组指定回传字段，避免扫描账号密码。
import json
# os：从分层加载的环境中取应用授权和目标多维表标识。
import os

# requests：复用同一 HTTP 连接请求飞书，只向官方域名发送授权头。
import requests

from common.feishu.auth import FeishuAuth
from pdd.publish.feishu import flatten_field


class RefreshProblem(Exception):
    """只传可展示的状态码，外部响应、账号和口令不进入任务日志。"""


class ShopDirectory:
    """只查询当前任务使用的两张表，客户端生命周期限于一次任务。"""

    def __init__(self):
        base = os.getenv("PDD_SHOP_CONFIG_BASE", "").strip()
        app_id = os.getenv("FEISHU_APP_ID")
        secret = os.getenv("FEISHU_APP_SECRET")
        if not base.isalnum() or not (app_id and secret):
            raise RefreshProblem("directory_not_configured")
        self.url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{base}/tables"
        self.http = requests.Session()
        self.auth = FeishuAuth(app_id, secret, session=self.http, timeout=15)

    def _get(self, path, params):
        try:
            response = self.http.get(
                self.url + path, params=params, timeout=15, allow_redirects=False,
                headers={"Authorization": "Bearer " + self.auth.get_tenant_access_token()},
            )
        except requests.RequestException as exc:
            raise RefreshProblem("directory_unavailable") from exc
        if response.status_code != 200:
            raise RefreshProblem("directory_unavailable")
        body = response.json()
        if body.get("code") != 0:
            raise RefreshProblem("directory_unavailable")
        return body["data"]

    def _pages(self, path, **params):
        params["page_size"] = 100
        while True:
            data = self._get(path, params)
            yield from data["items"]
            if not data.get("has_more"):
                return
            cursor = data.get("page_token")
            if not cursor or cursor == params.get("page_token"):
                raise RefreshProblem("directory_unavailable")
            params["page_token"] = cursor

    def list_shop_names(self):
        """列飞书「销售店铺」表里渠道=拼多多的全部店铺名。

        给 ``python -m pdd session refresh --list-shops`` 用：人手敲 ``--shop`` 时
        直接抄这里返回的名字，避免「哇爱旗舰店 / 哇爱-旗舰店」一字之差就
        ``shop_not_found``。

        只读两个字段（店铺名称 / 渠道），不碰账号密码列。
        """
        tables = {t["name"]: t["table_id"] for t in self._pages("")}
        if "销售店铺" not in tables:
            raise RefreshProblem("directory_schema_error")
        shops = self._pages(
            "/" + tables["销售店铺"] + "/records",
            filter='CurrentValue.[渠道]="拼多多"',
            field_names=json.dumps(["店铺名称", "渠道"], ensure_ascii=False),
        )
        names: list[str] = []
        for record in shops:
            name = flatten_field(record["fields"].get("店铺名称"))
            if isinstance(name, str) and name.strip() and name.strip() not in names:
                names.append(name.strip())
        return names

    def resolve(self, shop):
        tables = {t["name"]: t["table_id"] for t in self._pages("")}
        if not {"销售店铺", "平台账户"} <= tables.keys():
            raise RefreshProblem("directory_schema_error")
        channel = 'CurrentValue.[渠道]="拼多多"'
        shops = self._pages("/" + tables["销售店铺"] + "/records", filter=channel,
                            field_names=json.dumps(["店铺名称", "渠道"], ensure_ascii=False))
        matches = [r["record_id"] for r in shops if flatten_field(r["fields"].get("店铺名称")) == shop
                   and flatten_field(r["fields"].get("渠道")) == "拼多多"]
        if len(matches) != 1:
            raise RefreshProblem("shop_ambiguous" if matches else "shop_not_found")
        accounts = self._pages("/" + tables["平台账户"] + "/records", filter=channel,
                               field_names=json.dumps(["渠道", "账号状态", "店铺"], ensure_ascii=False))
        linked = [r for r in accounts if self._linked(r["fields"], matches[0])]
        active = [r for r in linked if flatten_field(r["fields"].get("账号状态")) == "启用"]
        if not active:
            raise RefreshProblem("account_disabled" if linked else "account_not_found")
        if len(active) != 1:
            raise RefreshProblem("account_ambiguous")
        return tables["平台账户"], active[0]["record_id"], matches[0]

    @staticmethod
    def _linked(fields, shop_id):
        return (flatten_field(fields.get("渠道")) == "拼多多"
                and any(shop_id in link.get("record_ids", []) for link in fields.get("店铺", [])
                        if isinstance(link, dict)))

    def _enabled_fields(self, selection):
        # 只取指定账户的一行。再次检查关联与状态，防止等待锁期间配置变更。
        table, account_id, shop_id = selection
        fields = self._get(f"/{table}/records/{account_id}", {})["record"]["fields"]
        if not self._linked(fields, shop_id) or flatten_field(fields.get("账号状态")) != "启用":
            raise RefreshProblem("account_binding_changed")
        return fields

    def _verification_phone(self, selection):
        """飞书「平台账户」的手机号码用于官方绑定手机输入框，空值交给操作人。"""
        value = flatten_field(self._enabled_fields(selection).get("手机号码"))
        return value.strip() if isinstance(value, str) else ""

    def credentials(self, selection):
        fields = self._enabled_fields(selection)
        account, password = (flatten_field(fields.get(k)) for k in ("账号", "密码"))
        if not all(isinstance(v, str) and v.strip() for v in (account, password)):
            raise RefreshProblem("credentials_missing")
        return account, password

