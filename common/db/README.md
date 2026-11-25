# db — 公共 MySQL 客户端

对照影刀 `module1`（CRUD）与 `module2`（关键词匹配 SQL）。凭据**只**来自环境变量，不写死密码。

## 环境变量

```bash
MYSQL_HOST=
MYSQL_USER=
MYSQL_PASSWORD=
MYSQL_DATABASE=
# 可选
# MYSQL_CHARSET=utf8mb4
# MYSQL_CONNECT_TIMEOUT=30
```

## 用法

```python
from common.db import MysqlClient, generate_sql_from_keywords

client = MysqlClient()  # 读 MYSQL_*
rows = client.query(table="上架规格信息表", fields="*", limit=10)
# 对齐影刀纯列表：
vals = client.query(table="上架规格信息表", fields="规格模版名称", as_list=True)

client.batch_insert(
    table="demo",
    fields="a,b",
    data_list=[["x", 1], ["y", 2]],
)

sql = generate_sql_from_keywords(["魅可", "粉底液"])
```

失败抛 `DbError`（不再像影刀那样返回错误字符串）。

`WHERE` 仍可传裸 SQL 片段；拼字面量时请自行防注入，优先用 `%s` + `params`。
