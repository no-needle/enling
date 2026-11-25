"""公共 db 包：配置与 SQL 工具单测（不连真实 MySQL）。"""

from __future__ import annotations

import pytest

from common.db.client import DbError, quote_ident
from common.db.config import DbConfigError, load_mysql_config
from common.db.keyword_sql import escape_keyword, generate_sql_from_keywords


def test_load_mysql_config_from_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MYSQL_HOST", "127.0.0.1")
    monkeypatch.setenv("MYSQL_USER", "u")
    monkeypatch.setenv("MYSQL_PASSWORD", "p")
    monkeypatch.setenv("MYSQL_DATABASE", "op")
    cfg = load_mysql_config()
    assert cfg["host"] == "127.0.0.1"
    assert cfg["user"] == "u"
    assert cfg["password"] == "p"
    assert cfg["database"] == "op"
    assert cfg["charset"] == "utf8mb4"
    assert cfg["connect_timeout"] == 30


def test_load_mysql_config_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("MYSQL_HOST", raising=False)
    monkeypatch.delenv("MYSQL_USER", raising=False)
    monkeypatch.delenv("MYSQL_PASSWORD", raising=False)
    monkeypatch.delenv("MYSQL_DATABASE", raising=False)
    with pytest.raises(DbConfigError):
        load_mysql_config()


def test_quote_ident():
    assert quote_ident("上架规格信息表") == "`上架规格信息表`"
    assert quote_ident("a`b") == "`a``b`"
    with pytest.raises(DbError):
        quote_ident("")


def test_escape_keyword():
    assert "%" in escape_keyword("a%b")
    assert "''" in escape_keyword("a'b")


def test_generate_sql_from_keywords():
    sql = generate_sql_from_keywords(["魅可", "粉底液"])
    assert "shangpinbiao" in sql
    assert "shangppin_name LIKE" in sql
    assert "match_count" in sql
    assert "LIMIT 1" in sql


def test_generate_sql_rejects_empty():
    with pytest.raises(ValueError):
        generate_sql_from_keywords([])
