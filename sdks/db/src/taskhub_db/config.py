# -*- coding: utf-8 -*-
"""MySQL 连接配置：仅从环境变量读取，禁止写死密码。

对照影刀 module1 的 DEFAULT_DB_CONFIG，本仓改成：
- ``MYSQL_HOST`` / ``MYSQL_USER`` / ``MYSQL_PASSWORD`` / ``MYSQL_DATABASE``
- 可选 ``MYSQL_CHARSET``（默认 utf8mb4）、``MYSQL_CONNECT_TIMEOUT``（默认 30）

知识点
------
- 凭据进仓库会泄漏；``.env`` 已被 gitignore，由 python-dotenv 或进程环境注入。
- ``connect_timeout`` 是建立 TCP/握手的秒数，不是查询超时。
"""

from __future__ import annotations

# os：读 MYSQL_* 环境变量。
import os

# typing：配置字典类型。
from typing import Any


class DbConfigError(ValueError):
    """缺少必要连接配置。"""


def load_mysql_config(
    *,
    host: str | None = None,
    user: str | None = None,
    password: str | None = None,
    database: str | None = None,
    charset: str | None = None,
    connect_timeout: int | float | None = None,
) -> dict[str, Any]:
    """组装 pymysql.connect 关键字参数。

    显式参数优先于环境变量；缺 host/user/password/database 时抛 ``DbConfigError``。
    """
    cfg: dict[str, Any] = {
        "host": (host if host is not None else os.getenv("MYSQL_HOST", "")).strip(),
        "user": (user if user is not None else os.getenv("MYSQL_USER", "")).strip(),
        "password": (
            password if password is not None else os.getenv("MYSQL_PASSWORD", "")
        ),
        "database": (
            database if database is not None else os.getenv("MYSQL_DATABASE", "")
        ).strip(),
        "charset": (
            charset
            if charset is not None
            else os.getenv("MYSQL_CHARSET", "utf8mb4")
        ).strip()
        or "utf8mb4",
    }
    # 密码允许空字符串（部分本地开发场景）；但 host/user/database 必须非空
    if not cfg["host"] or not cfg["user"] or not cfg["database"]:
        raise DbConfigError(
            "缺少 MySQL 配置。请设置 MYSQL_HOST / MYSQL_USER / MYSQL_PASSWORD / "
            "MYSQL_DATABASE（或构造 MysqlClient 时传入）。"
        )
    if cfg["password"] is None:
        cfg["password"] = ""
    else:
        cfg["password"] = str(cfg["password"])

    timeout_raw = (
        connect_timeout
        if connect_timeout is not None
        else os.getenv("MYSQL_CONNECT_TIMEOUT", "30")
    )
    try:
        cfg["connect_timeout"] = int(float(timeout_raw))
    except (TypeError, ValueError) as exc:
        raise DbConfigError(f"MYSQL_CONNECT_TIMEOUT 无效: {timeout_raw!r}") from exc
    return cfg
