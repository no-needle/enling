# db — 公共 MySQL 客户端

提供业务 MySQL 查询、批量写入和关键词匹配 SQL。生产由 Windows Worker 读取接码或业务数据，抖店和天猫的发布任务可写入商品及规格结果。恩零 Server 将任务、租约和权限写入独立 MySQL 调度库。 [Docker 生产部署](../../docs/TaskHub环境安装与部署.md#server)

## 环境变量

在 Worker 仓库根目录的 `.env` 或运行进程中配置业务数据库凭据。`MYSQL_HOST` 填 Worker 可以访问的内网地址或域名。使用 `compose.mysql.yaml` 或 `compose.data.yaml` 时，MySQL 容器在空卷首次启动时创建业务库。接入远程 MySQL 时使用已有业务库。两种方式都需要确认对应业务表已初始化或恢复。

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

以下示例先加载根目录 `.env`，再查询业务表。请在测试库中替换为实际表名。

```python
from taskhub_db import MysqlClient, generate_sql_from_keywords
from taskhub_core.envload import load_envs

load_envs()
client = MysqlClient()  # 读 MYSQL_*
rows = client.query(table="上架规格信息表", fields="*", limit=10)
# 用纯列表返回指定列。
vals = client.query(table="上架规格信息表", fields="规格模版名称", as_list=True)

sql = generate_sql_from_keywords(["魅可", "粉底液"])
```

批量写入示例会修改数据，使用测试库中已经建好的 `demo` 表。

```python
client.batch_insert(
    table="demo",
    fields="a,b",
    data_list=[["x", 1], ["y", 2]],
)
```

数据库操作失败会抛出 `DbError`。

在 `where` 中用 `%s` 留值占位，查询时通过 `params` 绑定值。表名、列名和 SQL 条件结构来自业务固定配置。
