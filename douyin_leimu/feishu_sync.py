"""飞书渠道类目 → 抓取抖音属性 → 新建属性模板表 → 回填源链接。

本模块不修改 ``common.feishu`` 公共 API：记录操作复用其 ``BitableClient``，
数据表/字段管理在本应用内通过飞书开放平台 Bitable v1 接口完成。

关键约定（对照目标多维体现有 36 张抖音属性模板表）：
- 表名形如 ``<渠道类目>_抖音``；
- 第一个字段是指标字段 ``属性模版名称``（公式）；
- 固定字段：``产品简称__`` / ``销售渠道`` / ``渠道类目`` 三个单向关联，以及 ``自动编号``；
- 类目属性必填字段名前加 ``*``；平台 select/multi_select 映射单选/多选，
  text/measure/multi_value_measure 映射多行文本；
- 源表 ``属性模版表`` 是超链接字段，回填 ``{"link": URL, "text": 表名}``。

标准库与第三方用途：
- ``dataclasses``：声明源表待处理类目；
- ``datetime``：生成本地时区时间和回填批次标识；
- ``json``：保存只读快照与运行报告；
- ``os``：读取飞书应用凭据（不写入报告/日志）；
- ``re``：规范化表名和字段选项；
- ``time``：写接口节流与飞书限流重试；
- ``pathlib``：定位输出报告；
- ``typing``：类型标注；
- ``requests``：调用飞书开放平台建表、字段和单条记录接口。
"""

from __future__ import annotations

# dataclasses：源表待处理类目。
from dataclasses import dataclass

# datetime：报告时间与快照时间。
from datetime import datetime

# json：保存报告和本地原始快照。
import json

# os：读取 FEISHU_APP_ID / FEISHU_APP_SECRET。
import os

# re：清洗表名中的空白和非法符号。
import re

# time：限流重试退避及写接口间隔。
import time

# Path：输出报告/快照路径。
from pathlib import Path

# typing：结构标注。
from typing import Any

# requests：飞书 HTTP 会话（记录方法复用 BitableClient 的同一 session）。
import requests

from common.feishu import BitableClient, FeishuApiError
from common.feishu.auth import FeishuAuth
from common.runlog import get_logger

from .browser import SchemaBrowser, default_session_path
from .schema import parse_property_definitions
from .service import TemplateCrawler, _atomic_write_json, _now_text


# 用户指定的源表与目标空间（均为飞书 Base token / data table id）。
SOURCE_BASE_TOKEN = "KSnEbQ4cZaovTUsTIdocLYqhnJc"
SOURCE_TABLE_ID = "tbl5YuGCyGjrC7DS"
SOURCE_VIEW_ID = "vewOztgFxu"
TARGET_BASE_TOKEN = "MPM2bmAuZaeQpys4JtMc5cA4ncg"
TARGET_HOST = "https://waibabymother.feishu.cn"

# 目标空间里现有的关联目标表，已通过只读 API 核对。
PRODUCT_TABLE_ID = "tblMVdKl1xPLaXDT"  # 销售产品
CHANNEL_TABLE_ID = "tblOXKo7f5YwhTYb"  # 销售渠道
CATEGORY_TABLE_ID = "tbl1ayn550QDwQha"  # 渠道类目

RESERVED_FIELDS = {"属性模版名称", "产品简称__", "销售渠道", "渠道类目", "自动编号"}


def _now_text() -> str:
    """生成本地时区、可被 JSON / 人工阅读的时间。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def plain_text(value: Any) -> str:
    """把飞书文本、关联、公式等多形态值统一为纯文本。

    飞书记录接口对文本字段可能返回字符串，也可能返回带 ``text`` 的片段数组；
    关联字段返回 ``[{"text": "...", "text_arr": [...]}]``。本函数只做展示/过滤，
    不改变任何将回写到飞书的原始结构。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "是" if value else ""
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "".join(plain_text(item) for item in value)
    if isinstance(value, dict):
        if "text" in value:
            return plain_text(value.get("text"))
        if "text_arr" in value:
            arr = value.get("text_arr")
            if isinstance(arr, list):
                return "".join(str(item) for item in arr)
        if "name" in value:
            return plain_text(value.get("name"))
        if "value" in value:
            return plain_text(value.get("value"))
    return ""


def url_text(value: Any) -> str:
    """提取飞书超链接字段里的链接/文本，供空值与冲突判断。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        for item in value:
            found = url_text(item)
            if found:
                return found
        return ""
    if isinstance(value, dict):
        return str(value.get("link") or value.get("text") or "").strip()
    return str(value).strip()


def url_field_is_empty(value: Any) -> bool:
    """源表属性模版表为空：None、空字符串、无 link/text 的对象/数组。"""
    return not url_text(value)


@dataclass(frozen=True)
class SourceCategory:
    """一条待处理的渠道类目记录。"""

    record_id: str
    code: str
    channel_category: str
    levels: tuple[str, ...]


def extract_missing_targets(
    records: list[dict[str, Any]],
    *,
    channel: str = "抖音",
) -> list[SourceCategory]:
    """只保留“销售渠道=指定渠道 且 属性模版表为空”的源记录。

    不对 BI 类目是否存在、采集状态或销售产品是否存在追加隐藏条件，避免漏掉用户
    明确要求处理的记录。按保留顺序返回，重复类目由后续同步逻辑按路径归并。
    """
    targets: list[SourceCategory] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        fields = record.get("fields") if isinstance(record.get("fields"), dict) else {}
        if plain_text(fields.get("销售渠道")).strip() != str(channel).strip():
            continue
        if not url_field_is_empty(fields.get("属性模版表")):
            continue
        record_id = str(record.get("record_id") or record.get("id") or "").strip()
        if not record_id:
            continue
        levels = [
            plain_text(fields.get(field_name)).strip()
            for field_name in ("一级类目", "二级类目", "三级类目", "四级类目")
        ]
        levels = [level for level in levels if level]
        if not levels:
            raise ValueError(f"源记录 {record_id} 缺少类目层级字段")
        targets.append(
            SourceCategory(
                record_id=record_id,
                code=plain_text(fields.get("渠道类目编号")).strip(),
                channel_category=plain_text(fields.get("渠道类目")).strip(),
                levels=tuple(levels),
            )
        )
    return targets


def _clean_name(value: str) -> str:
    """清掉零宽/首尾空白，并把表名里的斜杠等非法字符换成下划线。"""
    text = str(value or "")
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", "", text)
    text = re.sub(r"\s+", "", text)
    text = text.replace("／", "_").replace("/", "_")
    text = re.sub(r"[\\?*:\[\]]", "_", text)
    text = re.sub(r"_+", "_", text).strip("_ .")
    return text


def build_table_name(
    category_name: str,
    levels: tuple[str, ...] | list[str],
    resolved: dict[str, Any],
) -> str:
    """按现有表的命名规则生成 ``<渠道类目>_抖音``。

    常规记录使用源表 ``渠道类目``；若该值明显与叶子层级不一致（例如源记录
    00272 写成了“个人护理”，但三级是“护垫”），改用解析后的平台叶子名，避免
    为多个类目生成同名错误表。
    """
    source_name = _clean_name(category_name)
    last_level = _clean_name(levels[-1] if levels else "")
    path = [node for node in (resolved.get("path") or []) if isinstance(node, dict)]
    leaf_name = _clean_name(str(path[-1].get("name") or "")) if path else ""
    base = source_name if source_name and source_name == last_level else (leaf_name or last_level or source_name)
    if not base:
        raise ValueError("类目名称为空，不能生成飞书数据表名称")
    # 飞书表名上限 100 字符；保留 _抖音 后缀，给超长名称做确定性截断。
    max_base = max(1, 100 - len("_抖音"))
    base = base[:max_base].rstrip("_")
    return f"{base}_抖音"


def _field_options(row: dict[str, Any]) -> list[dict[str, str]]:
    """从 schema 行提取去重后的单选/多选选项名称（飞书只允许唯一名称）。"""
    names: list[str] = []
    seen: set[str] = set()
    for option in row.get("_options") or []:
        if not isinstance(option, dict):
            continue
        name = str(
            option.get("value_name")
            or option.get("name")
            or option.get("label")
            or option.get("value")
            or ""
        ).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return [{"name": name} for name in names]


def build_attribute_fields(schema_body: dict[str, Any]) -> list[dict[str, Any]]:
    """把抖音属性定义映射成飞书字段定义。

    类型口径与现有抖音属性模板表保持一致：
    - ``select`` → 单选(type=3)，选项取普通 options；
    - ``multi_select`` → 多选(type=4)，选项取普通 options；
    - ``text`` / ``measure`` / ``multi_value_measure`` / 其他 → 多行文本(type=1)；
    - 必填属性字段名前加 ``*``。
    """
    rows, _option_rows = parse_property_definitions(schema_body)
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        label = str(row.get("属性名称") or "").strip()
        if not label:
            continue
        field_name = ("*" if row.get("是否必填") == "是" else "") + label
        if field_name in RESERVED_FIELDS:
            raise ValueError(f"类目属性字段与系统字段冲突：{field_name}")
        if field_name in seen:
            raise ValueError(f"类目属性字段重名：{field_name}")
        seen.add(field_name)
        ui_type = str(row.get("平台类型") or "").strip().lower()
        if ui_type in {"select", "multi_select"}:
            options = _field_options(row)
            if not options:
                raise ValueError(f"属性「{label}」是选择类型但没有可用选项")
            typ = 3 if ui_type == "select" else 4
            fields.append(
                {
                    "field_name": field_name,
                    "type": typ,
                    "ui_type": "SingleSelect" if typ == 3 else "MultiSelect",
                    "property": {"options": options},
                }
            )
        else:
            fields.append({"field_name": field_name, "type": 1, "ui_type": "Text"})
    return fields


def base_link_fields() -> list[dict[str, Any]]:
    """三个固定单向关联字段 + 自动编号，与现有属性模板表一致。"""
    return [
        {
            "field_name": "产品简称__",
            "type": 18,
            "ui_type": "SingleLink",
            "property": {
                "multiple": False,
                "table_id": PRODUCT_TABLE_ID,
            },
        },
        {
            "field_name": "销售渠道",
            "type": 18,
            "ui_type": "SingleLink",
            "property": {"multiple": False, "table_id": CHANNEL_TABLE_ID},
        },
        {
            "field_name": "渠道类目",
            "type": 18,
            "ui_type": "SingleLink",
            "property": {"multiple": False, "table_id": CATEGORY_TABLE_ID},
        },
        {
            "field_name": "自动编号",
            "type": 1005,
            "ui_type": "AutoNumber",
            "property": {
                "auto_serial": {
                    "type": "custom",
                    "options": [
                        {"type": "created_time", "value": "yyyyMMdd"},
                        {"type": "system_number", "value": "2"},
                    ],
                }
            },
        },
    ]


def formula_placeholder_field() -> dict[str, Any]:
    """指标字段先用公式占位；建表拿到各字段 ID 后再回写完整公式。"""
    return {
        "field_name": "属性模版名称",
        "type": 20,
        "ui_type": "Formula",
        "property": {"formatter": "", "formula_expression": '""'},
    }


def _same_formula(actual: Any, expected: str) -> bool:
    """比较公式时忽略空白：飞书保存后会把换行/缩进压成紧凑表达式。"""
    compact = lambda value: re.sub(r"\s+", "", str(value or ""))
    return compact(actual) == compact(expected)


def build_formula_expression(table_id: str, field_ids: dict[str, str]) -> str:
    """按现有表语义生成属性模版名称公式。

    结果 = ``产品简称__ & "_" & 销售渠道 & "_" & 渠道类目 & "_" & 自动编号``，
    前三个字段任一为空时返回空字符串；字段引用必须是新表的真实 ID。
    """
    required_names = ("产品简称__", "销售渠道", "渠道类目", "自动编号")
    missing = [name for name in required_names if not field_ids.get(name)]
    if missing:
        raise ValueError(f"生成公式缺少字段 ID：{missing}")
    refs = {
        name: f"bitable::$table[{table_id}].$field[{field_ids[name]}]"
        for name in required_names
    }
    return (
        "IF(\n"
        "  OR(\n"
        f"    ISBLANK({refs['产品简称__']}),\n"
        f"    ISBLANK({refs['销售渠道']}),\n"
        f"    ISBLANK({refs['渠道类目']})\n"
        "  ),\n"
        '  "",\n'
        f"  {refs['产品简称__']} & \"_\" & {refs['销售渠道']} & \"_\" & "
        f"{refs['渠道类目']} & \"_\" & {refs['自动编号']}\n"
        ")"
    )


def build_table_plan(
    table_name: str,
    schema_body: dict[str, Any],
) -> dict[str, Any]:
    """汇总创建一张新表所需字段，返回可测试的纯数据结构。"""
    attributes = build_attribute_fields(schema_body)
    base = base_link_fields()
    # 属性计划生成时已与 RESERVED_FIELDS 比较；这里再核对最终字段集合。
    names = [field["field_name"] for field in base + attributes]
    if len(names) != len(set(names)):
        raise ValueError("最终字段名存在重复")
    return {
        "name": table_name,
        "initial_fields": [formula_placeholder_field(), *base, *attributes],
        "base_fields": base,
        "attribute_fields": attributes,
        "formula_field_name": "属性模版名称",
    }


class FeishuAdmin:
    """本应用私有的飞书记录/数据表/字段管理客户端。"""

    def __init__(
        self,
        *,
        base_url: str = "https://open.feishu.cn",
        timeout: float = 30,
        write_interval: float = 0.25,
    ) -> None:
        app_id = (os.getenv("FEISHU_APP_ID") or "").strip()
        app_secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
        if not app_id or not app_secret:
            raise FeishuApiError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET，先配置仓库根 .env")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.write_interval = max(0.0, float(write_interval))
        self.session = requests.Session()
        self.auth = FeishuAuth(
            app_id,
            app_secret,
            base_url=self.base_url,
            timeout=timeout,
            session=self.session,
        )
        self.records = BitableClient(
            app_id=app_id,
            app_secret=app_secret,
            base_url=self.base_url,
            timeout=timeout,
            session=self.session,
            auth=self.auth,
        )
        self.logger = get_logger("douyin_leimu.feishu")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.auth.get_tenant_access_token()}",
            "Content-Type": "application/json; charset=utf-8",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """调用飞书开放接口；限流/写冲突做短退避重试，鉴权失效刷新一次。"""
        url = self.base_url + path
        retryable = {1254290, 1254291, 1254607, 1255001, 1255002, 1255040}
        auth_codes = {99991661, 99991663, 99991668, 99991669}
        refreshed = False
        last_error: Exception | None = None
        for attempt in range(4):
            response = self.session.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=payload,
                timeout=self.timeout,
            )
            try:
                body = response.json()
            except ValueError as exc:
                raise FeishuApiError(
                    f"飞书响应非 JSON：{method} {path} HTTP {response.status_code}"
                ) from exc
            if not isinstance(body, dict):
                raise FeishuApiError(f"飞书响应异常：{method} {path}")
            code = body.get("code")
            if response.ok and code == 0:
                data = body.get("data")
                return data if isinstance(data, dict) else {}
            if code in auth_codes and not refreshed:
                refreshed = True
                self.auth.get_tenant_access_token(force_refresh=True)
                continue
            message = f"飞书接口失败：{method} {path} code={code} msg={body.get('msg')}"
            last_error = FeishuApiError(
                message,
                code=code,
                msg=body.get("msg"),
                body=body,
            )
            if (code in retryable or response.status_code >= 500) and attempt < 3:
                time.sleep(0.6 * (attempt + 1))
                continue
            raise last_error
        raise last_error or FeishuApiError(f"飞书接口失败：{method} {path}")

    def _paged(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """分页读取 tables / fields / records 的 items。"""
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        for _ in range(100):
            query = dict(params or {})
            query["page_size"] = 100
            if page_token:
                query["page_token"] = page_token
            data = self._request("GET", path, params=query)
            items.extend(item for item in (data.get("items") or []) if isinstance(item, dict))
            if not data.get("has_more"):
                return items
            page_token = data.get("page_token") or None
            if not page_token:
                return items
        raise FeishuApiError(f"飞书分页超过保护上限：{path}")

    def list_tables(self, app_token: str) -> list[dict[str, Any]]:
        return self._paged(f"/open-apis/bitable/v1/apps/{app_token}/tables")

    def list_fields(self, app_token: str, table_id: str) -> list[dict[str, Any]]:
        return self._paged(f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields")

    def create_table(self, app_token: str, table_payload: dict[str, Any]) -> dict[str, Any]:
        if self.write_interval:
            time.sleep(self.write_interval)
        return self._request(
            "POST",
            f"/open-apis/bitable/v1/apps/{app_token}/tables",
            payload={"table": table_payload},
        )

    def create_field(self, app_token: str, table_id: str, field_payload: dict[str, Any]) -> dict[str, Any]:
        if self.write_interval:
            time.sleep(self.write_interval)
        return self._request(
            "POST",
            f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields",
            payload=field_payload,
        )

    def update_field(
        self,
        app_token: str,
        table_id: str,
        field_id: str,
        field_payload: dict[str, Any],
    ) -> dict[str, Any]:
        if self.write_interval:
            time.sleep(self.write_interval)
        return self._request(
            "PUT",
            f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields/{field_id}",
            payload=field_payload,
        )

    def list_records(self, app_token: str, table_id: str) -> list[dict[str, Any]]:
        return self.records.list_records(app_token, table_id)

    def get_record(self, app_token: str, table_id: str, record_id: str) -> dict[str, Any]:
        data = self.records.get_record(app_token, table_id, record_id)
        record = data.get("record") if isinstance(data, dict) else None
        return record if isinstance(record, dict) else data

    def update_record(self, app_token: str, table_id: str, record_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        """更新单条记录；走本客户端的错误体解析和写冲突/限流重试，便于定位源回填失败。"""
        if self.write_interval:
            time.sleep(self.write_interval)
        return self._request(
            "PUT",
            f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}",
            payload={"fields": fields},
        )


def _field_type(field: dict[str, Any]) -> int | None:
    try:
        return int(field.get("type"))
    except (TypeError, ValueError):
        return None


def _validate_existing_field(existing: dict[str, Any], expected: dict[str, Any]) -> None:
    """核对重复执行时已有字段兼容；类型或关联目标不一致就停下，避免错改用户表。"""
    name = expected.get("field_name")
    if _field_type(existing) != expected.get("type"):
        raise ValueError(
            f"表字段「{name}」类型不一致：已有 {existing.get('type')}，期望 {expected.get('type')}"
        )
    expected_type = expected.get("type")
    existing_prop = existing.get("property") if isinstance(existing.get("property"), dict) else {}
    expected_prop = expected.get("property") if isinstance(expected.get("property"), dict) else {}
    if expected_type in {18, 21}:
        if existing_prop.get("table_id") != expected_prop.get("table_id"):
            raise ValueError(f"关联字段「{name}」关联目标不一致")
        if bool(existing_prop.get("multiple", True)) != bool(expected_prop.get("multiple", False)):
            raise ValueError(f"关联字段「{name}」多值设置不一致")
    if expected_type in {3, 4}:
        got = [
            str(option.get("name") or "")
            for option in (existing_prop.get("options") or [])
            if isinstance(option, dict)
        ]
        want = [
            str(option.get("name") or "")
            for option in (expected_prop.get("options") or [])
            if isinstance(option, dict)
        ]
        if got != want:
            raise ValueError(f"选项字段「{name}」选项集合与目标 schema 不一致")


def ensure_template_table(
    admin: FeishuAdmin,
    *,
    plan: dict[str, Any],
    existing_tables: dict[str, dict[str, Any]],
    target_base_token: str | None = None,
    target_host: str | None = None,
) -> dict[str, Any]:
    """创建或复用一张属性模板表，并补齐字段和公式。

    ``target_base_token`` / ``target_host`` 默认沿用抖音模板空间；拼多多传入自身空间。
    返回值包含 table_id/table_url/action/fields_added。新表初始字段直接带公式占位，
    随后按实际生成的字段 ID 更新为完整属性模版名称公式；任何步骤失败都不回填源链接。
    """
    target_base = target_base_token or TARGET_BASE_TOKEN
    target_host = (target_host or TARGET_HOST).rstrip("/")
    from_table = f"{target_host}/base/{target_base}?table="
    action = "reused"
    table_id = ""
    existing = existing_tables.get(plan["name"])
    if existing:
        table_id = str(existing.get("table_id") or "")
    else:
        if len(existing_tables) >= 100:
            raise ValueError("目标多维表已接近 100 张数据表/仪表盘上限，停止新建")
        result = admin.create_table(
            target_base,
            {
                "name": plan["name"],
                "default_view_name": "表格",
                "fields": plan["initial_fields"],
            },
        )
        table_id = str(result.get("table_id") or "")
        if not table_id:
            raise FeishuApiError(f"创建数据表成功但响应缺少 table_id：{plan['name']}")
        action = "created"
        existing_tables[plan["name"]] = {"table_id": table_id, "name": plan["name"]}

    fields = admin.list_fields(target_base, table_id)
    by_name = {str(field.get("field_name")): field for field in fields}
    if action == "reused":
        # 同名表可能属于用户；必须看到现有属性模板表的整套基础字段后才继续补字段/公式。
        base_names = [field["field_name"] for field in plan["base_fields"]]
        if any(name not in by_name for name in base_names):
            raise ValueError(
                f"同名数据表「{plan['name']}」缺少属性模板表基础字段，停止修改这张已有表"
            )
    expected_non_formula = [*plan["base_fields"], *plan["attribute_fields"]]
    fields_added: list[str] = []
    for expected in expected_non_formula:
        name = expected["field_name"]
        current = by_name.get(name)
        if current:
            _validate_existing_field(current, expected)
            continue
        admin.create_field(target_base, table_id, expected)
        fields_added.append(name)

    formula_name = plan["formula_field_name"]
    current_formula = by_name.get(formula_name)
    if current_formula and _field_type(current_formula) != 20:
        raise ValueError(f"字段「{formula_name}」已存在但类型不是公式")
    if not current_formula:
        # 已存在但缺少公式字段的复用表：先创建公式字段，下一步再写入完整表达式。
        admin.create_field(
            target_base,
            table_id,
            {"field_name": formula_name, "type": 20, "ui_type": "Formula"},
        )
        fields_added.append(formula_name)

    fields = admin.list_fields(target_base, table_id)
    by_name = {str(field.get("field_name")): field for field in fields}
    missing = [
        field["field_name"]
        for field in expected_non_formula
        if field["field_name"] not in by_name
    ]
    if missing:
        raise FeishuApiError(f"表创建/补字段后仍缺少字段：{missing}")
    if formula_name not in by_name:
        raise FeishuApiError("创建公式字段后仍未在字段列表中找到「属性模版名称」")
    formula_field = by_name[formula_name]
    if _field_type(formula_field) != 20:
        raise ValueError(f"字段「{formula_name}」类型不是公式")
    field_ids = {
        name: str(field.get("field_id") or "")
        for name, field in by_name.items()
        if field.get("field_id")
    }
    expression = build_formula_expression(table_id, field_ids)
    formula_prop = {
        "formatter": "",
        "formula_expression": expression,
        "type": {"data_type": 1},
    }
    current_prop = formula_field.get("property") if isinstance(formula_field.get("property"), dict) else {}
    if not _same_formula(current_prop.get("formula_expression"), expression):
        admin.update_field(
            target_base,
            table_id,
            str(formula_field.get("field_id") or ""),
            {
                "field_name": formula_name,
                "type": 20,
                "ui_type": "Formula",
                "property": formula_prop,
            },
        )

    # 最后回读一次，确保使用方拿到的不是“字段有了但公式仍是占位”的半成品。
    fields = admin.list_fields(target_base, table_id)
    final_by_name = {str(field.get("field_name")): field for field in fields}
    final_formula = final_by_name.get(formula_name) or {}
    final_prop = final_formula.get("property") if isinstance(final_formula.get("property"), dict) else {}
    if _field_type(final_formula) != 20:
        raise FeishuApiError("公式字段回读校验失败：类型不是 20")
    if not _same_formula(final_prop.get("formula_expression"), expression):
        raise FeishuApiError("公式字段回读校验失败：公式表达式未写入")
    return {
        "table_id": table_id,
        "table_url": f"{from_table}{table_id}",
        "action": action,
        "fields_added": fields_added,
        "field_count": len(fields),
    }


def backfill_source_records(
    admin: FeishuAdmin,
    *,
    records: list[SourceCategory],
    table_id: str,
    table_name: str,
    table_url: str,
    channel: str = "抖音",
) -> list[dict[str, str]]:
    """回填源表超链接；写入前回读，避免覆盖并发修改或其它链接。"""
    actions: list[dict[str, str]] = []
    for source in records:
        fresh = admin.get_record(SOURCE_BASE_TOKEN, SOURCE_TABLE_ID, source.record_id)
        fields = fresh.get("fields") if isinstance(fresh.get("fields"), dict) else {}
        if plain_text(fields.get("销售渠道")).strip() != str(channel).strip():
            raise ValueError(
                f"源记录 {source.record_id} 的销售渠道已变化，停止回填"
            )
        fresh_levels = tuple(
            level
            for level in (
                plain_text(fields.get(name)).strip()
                for name in ("一级类目", "二级类目", "三级类目", "四级类目")
            )
            if level
        )
        if fresh_levels != source.levels:
            raise ValueError(
                f"源记录 {source.record_id} 的类目层级已变化，停止回填"
            )
        current_link = url_text(fields.get("属性模版表"))
        if current_link:
            if table_id in current_link:
                actions.append({"record_id": source.record_id, "action": "already_linked"})
                continue
            raise ValueError(
                f"源记录 {source.record_id} 已有其它属性模版表链接，停止覆盖"
            )
        admin.update_record(
            SOURCE_BASE_TOKEN,
            SOURCE_TABLE_ID,
            source.record_id,
            {"属性模版表": {"link": table_url, "text": table_name}},
        )
        # 写后单条回读确认链接实际生效，不把 HTTP 200 当作最终成功。
        verify = admin.get_record(SOURCE_BASE_TOKEN, SOURCE_TABLE_ID, source.record_id)
        verify_fields = verify.get("fields") if isinstance(verify.get("fields"), dict) else {}
        if table_id not in url_text(verify_fields.get("属性模版表")):
            raise FeishuApiError(
                f"源记录 {source.record_id} 回填后未读到目标表链接"
            )
        actions.append({"record_id": source.record_id, "action": "updated"})
    return actions


def _snapshot_source_targets(targets: list[SourceCategory]) -> dict[str, Any]:
    """生成只含待处理源记录定位信息的本地快照，便于回滚/复核。"""
    return {
        "generated_at": _now_text(),
        "source_base": SOURCE_BASE_TOKEN,
        "source_table": SOURCE_TABLE_ID,
        "source_view": SOURCE_VIEW_ID,
        "target_base": TARGET_BASE_TOKEN,
        "targets": [
            {
                "record_id": target.record_id,
                "渠道类目编号": target.code,
                "渠道类目": target.channel_category,
                "levels": list(target.levels),
            }
            for target in targets
        ],
    }


def run_feishu_sync(
    *,
    output_dir: str | Path,
    title: str = "属性模板采集",
    pic_urls: list[str] | None = None,
    refresh: bool = False,
    request_interval: float = 1.0,
    limit: int | None = None,
    session_path: str | Path | None = None,
    shop: str | None = None,
) -> dict[str, Any]:
    """执行一次“读源表 → 抓属性 → 建表/补字段/写公式 → 回填链接”。

    幂等要点：
    - 源表只处理抖音且属性模版表为空的记录；
    - 表按 ``<渠道类目>_抖音`` 名称复用，已有表只补缺失字段并校正公式；
    - 属性抓取沿用 TemplateCrawler 的本地原始 schema 缓存；
    - 源链接写入前回读，已有同一表链接视为完成，其它非空链接报冲突不覆盖。
    """
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    logger = get_logger("douyin_leimu.feishu")
    admin = FeishuAdmin()
    source_records = admin.list_records(SOURCE_BASE_TOKEN, SOURCE_TABLE_ID)
    targets = extract_missing_targets(source_records)
    total_missing = len(targets)
    if limit is not None:
        if limit <= 0:
            raise ValueError("--feishu-limit 需为正整数")
        targets = targets[:limit]
    _atomic_write_json(output / "data" / "feishu_source_snapshot.json", _snapshot_source_targets(targets))

    report: dict[str, Any] = {
        "generated_at": _now_text(),
        "source_base": SOURCE_BASE_TOKEN,
        "source_table": SOURCE_TABLE_ID,
        "source_view": SOURCE_VIEW_ID,
        "target_base": TARGET_BASE_TOKEN,
        "total_missing": total_missing,
        "selected": len(targets),
        "categories": [],
        "summary": {"success": 0, "failed": 0, "tables_created": 0, "tables_reused": 0, "links_updated": 0},
    }
    report_path = output / "reports" / "feishu_sync_report.json"
    if not targets:
        report["generated_at"] = _now_text()
        _atomic_write_json(report_path, report)
        return report

    # 同一完整中文路径的重复行归并能共用一次抓取和同一张新表。
    groups: dict[tuple[str, ...], list[SourceCategory]] = {}
    for target in targets:
        groups.setdefault(target.levels, []).append(target)
    specs = [list(levels) for levels in groups.keys()]
    logger.info("步骤:飞书同步待处理源记录=%s 唯一类目=%s", len(targets), len(groups))

    with SchemaBrowser(session_path=session_path or default_session_path(), shop=shop) as browser:
        client = browser.client
        if client is None:
            raise RuntimeError("浏览器会话初始化未返回 DoudianClient")
        crawler = TemplateCrawler(
            client,
            browser.fetch_schema,
            output_dir=output,
            title=title,
            pic_urls=pic_urls or [],
            refresh=refresh,
            request_interval=request_interval,
        )
        crawl_reports = crawler.run_specs(specs)

    existing_list = admin.list_tables(TARGET_BASE_TOKEN)
    existing_by_name = {
        str(table.get("name") or ""): table
        for table in existing_list
        if table.get("name") and table.get("table_id")
    }

    for index, ((levels, records), crawl) in enumerate(zip(groups.items(), crawl_reports), start=1):
        row: dict[str, Any] = {
            "序号": index,
            "渠道类目编号": [target.code for target in records],
            "源记录ID": [target.record_id for target in records],
            "输入类目": list(levels),
            "状态": "失败",
            "错误": "",
            "表名": "",
            "表ID": "",
            "表链接": "",
            "表操作": "",
            "字段数": 0,
            "补建字段": [],
            "回填记录": [],
        }
        try:
            if crawl.get("状态") not in {"成功", "复用缓存"}:
                raise RuntimeError(crawl.get("错误") or "属性抓取未成功")
            category = crawl.get("_category")
            body = crawl.get("_body")
            if not isinstance(category, dict) or not isinstance(body, dict):
                raise RuntimeError("属性抓取结果缺少解析后的类目或原始 Schema")
            leaf_id = str(category.get("category_leaf_id") or category.get("category_id") or "")
            if not leaf_id:
                raise RuntimeError("类目解析结果缺少叶子 ID")
            pilot = records[0]
            table_name = build_table_name(pilot.channel_category, pilot.levels, category)
            plan = build_table_plan(table_name, body)
            table_result = ensure_template_table(
                admin,
                plan=plan,
                existing_tables=existing_by_name,
            )
            row.update(
                {
                    "表名": table_name,
                    "表ID": table_result["table_id"],
                    "表链接": table_result["table_url"],
                    "表操作": table_result["action"],
                    "字段数": table_result["field_count"],
                    "补建字段": table_result["fields_added"],
                    "叶子类目ID": leaf_id,
                    "标准路径": category.get("full_path") or "",
                    "属性模板文件": crawl.get("属性模板文件") or "",
                }
            )
            backfill = backfill_source_records(
                admin,
                records=records,
                table_id=table_result["table_id"],
                table_name=table_name,
                table_url=table_result["table_url"],
            )
            row["回填记录"] = backfill
            row["状态"] = "成功"
            report["summary"]["success"] += 1
            if table_result["action"] == "created":
                report["summary"]["tables_created"] += 1
            else:
                report["summary"]["tables_reused"] += 1
            report["summary"]["links_updated"] += sum(
                1 for action in backfill if action.get("action") == "updated"
            )
            logger.info(
                "步骤:飞书同步成功 category=%s table=%s(%s) action=%s links=%s",
                category.get("full_path") or "",
                table_name,
                table_result["table_id"],
                table_result["action"],
                len(backfill),
            )
        except Exception as exc:  # noqa: BLE001 — 单类目失败保留现场并继续下一类目
            row["状态"] = "失败"
            row["错误"] = f"{type(exc).__name__}: {exc}"
            report["summary"]["failed"] += 1
            logger.error(
                "步骤:飞书同步失败 category=%s error=%s",
                " > ".join(levels),
                row["错误"],
            )
        report["categories"].append(row)

    report["generated_at"] = _now_text()
    _atomic_write_json(report_path, report)
    return report
