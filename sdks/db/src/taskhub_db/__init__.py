# -*- coding: utf-8 -*-
"""公共 MySQL 操作包（多业务可复用）。

对照影刀 module1（CRUD）与 module2（关键词 SQL）；凭据只读环境变量。
"""

from .client import DbError, MysqlClient, quote_ident
from .config import DbConfigError, load_mysql_config
from .keyword_sql import escape_keyword, generate_sql_from_keywords

__all__ = [
    "DbConfigError",
    "DbError",
    "MysqlClient",
    "escape_keyword",
    "generate_sql_from_keywords",
    "load_mysql_config",
    "quote_ident",
]
