# -*- coding: utf-8 -*-
"""请求/响应 Pydantic 模型（管理 API + ack body）。"""

from __future__ import annotations

# ipaddress：解析 IPv4 和 IPv6，校验网页登记的设备地址。
from ipaddress import ip_address

# typing：任意 JSON。
from typing import Any

# pydantic：FastAPI 请求体校验。
from pydantic import BaseModel, Field, field_validator, model_validator


class AckBody(BaseModel):
    """商品 / 调度共用 ack 体。"""

    task_id: str
    ok: bool = True
    skipped: bool = False
    error: str = ""
    result: Any = None
    leased_until: str | None = None
    run_id: str | None = None


class ProductStatusBody(BaseModel):
    channel: str
    shop: str
    link_no: str
    status: str
    note: str = ""


class ProductRequeueBody(BaseModel):
    channel: str
    shop: str
    link_no: str


class AdminImportProduct(BaseModel):
    """按渠道与店铺导入待处理商品，或按查询结果中的任务 ID 导入。"""

    channel: str = ""
    shop: str = ""
    task_ids: list[str] | None = Field(default=None, min_length=1, max_length=1000)


class AdminCopyLegacyProduct(BaseModel):
    """以列表查询条件核对现网来源，只复制明确勾选的任务。"""

    channel: str = ""
    shop: str = ""
    status: str | None = None
    task_ids: list[str] = Field(min_length=1, max_length=200)


class AdminCreateProduct(BaseModel):
    channel: str
    shop: str
    link_no: str = ""
    record_id: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)


class AdminUpstreamConfig(BaseModel):
    """上游输入与输出映射，目标字段位于下游 payload 顶层。"""

    job: str = Field(min_length=1)
    payload: dict[str, Any] | None = None
    device_ids: list[str] = Field(default_factory=list)
    result_key: str = ""
    target_key: str = Field(default="task_param", pattern=r"^[a-zA-Z][a-zA-Z0-9_]*$")


class AdminCreateDispatch(BaseModel):
    """创建设备调度任务。

    - ``job``：须对应已启用的「应用」``job_name``
    - ``schedule_type``：immediate / once_at / cron
    - ``schedule_expr``：once_at 为 ISO 时间；cron 为 5 段表达式
    - ``assign_device``：是否手动指定设备；False 时仍遵守账号的登录设备限制
    - ``priority``：越大越优先
    - ``payload``：任务参数（原样交给 run_job）
    """

    workflow_name: str = Field(default="", max_length=255)
    job: str
    payload: dict[str, Any] = Field(default_factory=dict)
    env_packages: list[str] = Field(default_factory=list)
    device_id: str = ""
    device_ids: list[str] = Field(default_factory=list)
    assign_device: bool = False
    priority: int = 0
    schedule_type: str = "immediate"
    schedule_expr: str = ""
    # 飞书可直接传业务店名，服务端按渠道解析为稳定编号，避免同名店串号。
    channel: str = ""
    shop: str = ""
    shop_name: str = ""
    shop_key: str = ""
    account_name: str = ""
    # 过期：显式时刻 / 相对秒 / 快捷；都空 = 永不过期
    expires_at: str = ""
    expire_in_sec: int | None = None
    expire_preset: str = "never"
    prepare_feishu: bool = False
    upstream: AdminUpstreamConfig | None = None

    @field_validator("job")
    @classmethod
    def _job_required(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            raise ValueError("job 不能为空")
        return s

    @model_validator(mode="after")
    def _check_schedule_and_device(self) -> AdminCreateDispatch:
        kind = (self.schedule_type or "immediate").strip().lower()
        if kind in ("once_at", "at", "once", "定点") and not (
            self.schedule_expr or ""
        ).strip():
            raise ValueError("once_at 需要 schedule_expr（ISO 时间）")
        if kind in ("cron", "crontab") and not (self.schedule_expr or "").strip():
            raise ValueError("cron 需要 schedule_expr（如 */5 * * * *）")
        if self.assign_device and not (self.device_id.strip() or any(d.strip() for d in self.device_ids)):
            raise ValueError("请至少指定一台运行设备")
        if self.expire_in_sec is not None and int(self.expire_in_sec) <= 0:
            raise ValueError("expire_in_sec 须为正整数秒")
        return self


class AdminCreateApp(BaseModel):
    """登记可调度应用（脚本）。"""

    job_name: str
    display_name: str = ""
    description: str = ""
    env_packages: list[str] = Field(default_factory=list)
    default_payload: dict[str, Any] = Field(default_factory=dict)
    # 全局名额由多台 Worker 共享，单台机器的八个普通任务位置不能用作应用上限。
    max_concurrency: int = Field(default=1, ge=1, strict=True)
    # 独立于应用总开关，局部更新未传此字段时不覆盖已有降级策略。
    downgrade_enabled: bool | None = Field(default=None, strict=True)
    enabled: bool = True

    @field_validator("job_name")
    @classmethod
    def _name_required(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            raise ValueError("job_name 不能为空")
        return s


class AdminUpdateApp(BaseModel):
    display_name: str | None = None
    description: str | None = None
    env_packages: list[str] | None = None
    default_payload: dict[str, Any] | None = None
    max_concurrency: int | None = Field(default=None, ge=1, strict=True)
    # 独立于应用总开关，局部更新未传此字段时不覆盖已有降级策略。
    downgrade_enabled: bool | None = Field(default=None, strict=True)
    enabled: bool | None = None


class AdminUpdateDispatchPayload(BaseModel):
    """替换可编辑的业务参数，更新时间用于检测并发修改。"""

    payload: dict[str, Any]
    expected_updated_at: str | None = None


class AdminBatchDispatch(BaseModel):
    """批量任务操作：pause / resume / cancel / delete。"""

    action: str
    task_ids: list[str] = Field(default_factory=list)
    # 整组删除只接收组号，成员由服务端在事务里重新核对。
    workflow_ids: list[str] = Field(default_factory=list, max_length=500)
    workflow_id: str = ""
    workflow_name: str = Field(default="", max_length=255)


class _DeviceAddressBody(BaseModel):
    """统一校验新增和编辑设备时提交的地址。"""

    # 本机监护池最多容纳八个普通任务和一个浏览器任务。
    max_concurrency: int | None = Field(default=None, ge=1, le=9, strict=True)
    ip_address: str | None = None
    mesh_node_id: str | None = Field(default=None, max_length=256)

    @field_validator("ip_address")
    @classmethod
    def _validate_ip_address(cls, value: str | None) -> str | None:
        # 编辑时省略字段保留旧值，明确提交空字符串则清除地址。
        if value is None:
            return None
        value = value.strip()
        if not value:
            return ""
        try:
            return str(ip_address(value))
        except ValueError:
            raise ValueError("请输入有效的 IPv4 或 IPv6 地址") from None


class AdminCreateDevice(_DeviceAddressBody):
    device_id: str
    display_name: str = ""
    note: str = ""
    enabled: bool = True


class AdminUpdateDevice(_DeviceAddressBody):
    display_name: str | None = None
    note: str | None = None
    enabled: bool | None = None


class AdminCreateChannel(BaseModel):
    """只登记业务分类，平台标识不授予任何执行权限。"""

    name: str = Field(max_length=64)
    platform: str = Field(default="", max_length=64)


class AdminCreateShop(BaseModel):
    name: str
    shop_key: str = ""
    channel: str = ""
    platform: str = ""
    note: str = ""
    enabled: bool = True


class AdminUpdateShop(BaseModel):
    name: str | None = None
    channel: str | None = None
    platform: str | None = None
    note: str | None = None
    enabled: bool | None = None


class AdminCreateAccount(BaseModel):
    account_name: str
    # phone 优先；login_id 兼容旧客户端（同列：手机号）
    phone: str = ""
    login_id: str = ""
    password: str = ""
    login_device_ids: list[str] = Field(default_factory=list)
    note: str = ""
    enabled: bool = True


class AdminUpdateAccount(BaseModel):
    account_name: str | None = None
    phone: str | None = None
    login_id: str | None = None
    # None/空 = 不改密码；非空才覆盖
    password: str | None = None
    login_device_ids: list[str] | None = None
    note: str | None = None
    enabled: bool | None = None


class HeartbeatDeviceBody(BaseModel):
    device_id: str
    meta: dict[str, Any] = Field(default_factory=dict)


class HeartbeatRpaBody(BaseModel):
    device_id: str
    service: str = "scheduler"
    meta: dict[str, Any] = Field(default_factory=dict)


class WorkflowStep(BaseModel):
    """序号从 1 开始，依赖只能指向已声明的步骤，从结构上排除环。"""

    job: str = Field(pattern=r"^plugin_[a-z][a-z0-9_]{0,63}$")
    payload: dict[str, Any]
    after: list[int] = Field(default_factory=list, max_length=31)
    device: str = Field(default="", max_length=255)


class WorkflowPlan(BaseModel):
    """整组限制为 32 步，避免一次请求长期持有队列写锁。"""

    name: str = Field(min_length=1, max_length=255)
    # 模板引用由套件摘要和模板序号组成，未指定时继续允许手动编排。
    template: str = Field(default="", max_length=68)
    steps: list[WorkflowStep] = Field(min_length=2, max_length=32)
