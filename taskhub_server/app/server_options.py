"""在数据库连接前加载服务器配置。只允许登记过的键，密钥只写，避免普通设置接口泄露凭据。"""
import os  # 启动时把页面保存值交给现有 getenv 调用方。
import json  # 本地 JSON 无需先连接待配置的数据库。
import threading  # 串行合并同一服务进程中的增量修改。
from pathlib import Path  # 配置路径由部署者指定，浏览器不能指定文件名。
from tempfile import NamedTemporaryFile  # 同目录原子替换，断电时保留完整旧版。
from urllib.parse import urlsplit  # 校验地址并阻止在普通字段夹带密码。

_FILE = Path(os.getenv("ENLING_SERVER_CONFIG") or Path(__file__).resolve().parents[1] / "data/server.json")
_LOCK = threading.Lock()
_GROUPS = {
    "服务与访问": "HOST:监听地址 PORT:监听端口 TOKEN:设备网关令牌 JWT_SECRET:登录签名密钥 JWT_EXPIRE_SEC:登录有效期（秒）",
    "任务调度": "LEASE_SECONDS:任务租约（秒） MAX_RUN_SECONDS:最长执行时间（秒） HEARTBEAT_TIMEOUT_SEC:离线阈值（秒）",
    "数据库": "DB_BACKEND:存储类型 MYSQL_HOST:数据库主机 MYSQL_PORT:数据库端口 MYSQL_DATABASE:数据库名 MYSQL_USER:用户名 MYSQL_PASSWORD:密码",
    "Redis 通知": "REDIS_URL:连接地址（含密码） REDIS_CHANNEL:通知频道",
    "应用中心": "ENLING_MARKET_URL:应用中心地址 ENLING_MARKET_KEY:企业密钥 ENLING_PLUGIN_PUBLIC_KEY:插件验签公钥",
    "设备与升级": "UPDATE_WORKER_KEYS:设备密钥映射（JSON） UPDATE_DOCKER_KEY:容器更新密钥",
    "外部服务": "LEGACY_BASE_URL:旧网关地址 LEGACY_TOKEN:旧网关令牌 MESH_URL:远程管理地址",
}
_DEFAULT = dict(HOST="127.0.0.1", PORT="8088", MYSQL_PORT="3306", JWT_EXPIRE_SEC="604800",
                LEASE_SECONDS="600", MAX_RUN_SECONDS="7200", HEARTBEAT_TIMEOUT_SEC="90")
_FIELDS = {}
for group, fields in _GROUPS.items():
    for item in fields.split():
        name, label = item.split(":")
        key = name if name.startswith("ENLING_") else "TASKHUB_" + name
        _FIELDS[key] = dict(group=group, label=label, default=_DEFAULT.get(name,""),
                            secret=name.endswith(("PASSWORD","TOKEN","SECRET","_KEY","_KEYS","REDIS_URL")))

def _read():
    return json.loads(_FILE.read_text("utf8")) if _FILE.exists() else {}

def _apply():
    # 仅启动时覆盖，避免连接池、签名和正在执行的任务在半途切换配置。
    for key, value in _read().items():
        if key in _FIELDS:
            os.environ[key] = value

def _view(config):
    saved = _read()
    rows = []
    for key, spec in _FIELDS.items():
        alias = key.removeprefix("TASKHUB_") if key.startswith(("TASKHUB_MYSQL_", "TASKHUB_REDIS_")) else key
        value = saved.get(key, config.get(key) or config.get(alias) or spec["default"])
        if key.endswith("_URL") and ("@" in value or "?" in value):
            spec = dict(spec, secret=True)
        rows.append(dict(spec, key=key, value="" if spec["secret"] else value, configured=bool(value)))
    return rows

def _save(changes):
    import ipaddress  # 安装版只允许绑定本机 IP 或全部网卡。
    with _LOCK:
        data = _read()
        for key, value in changes.items():
            if key not in _FIELDS or not isinstance(value,str) or len(value)>8192 or "\0" in value:
                raise ValueError("配置项无效")
            if not value and _FIELDS[key]["secret"]:
                continue
            if not value.strip():
                data.pop(key,None)
                continue
            if key.endswith(("_PORT","_SEC","_SECONDS")):
                if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= (65535 if key.endswith("_PORT") else 31536000):
                    raise ValueError("端口或秒数超出范围")
            if key=="TASKHUB_UPDATE_WORKER_KEYS":
                keys=json.loads(value)
                if not isinstance(keys,dict) or not all(k.strip() and isinstance(v,str) and len(v)>=24 for k,v in keys.items()):
                    raise ValueError("设备密钥映射无效")
            if key=="TASKHUB_UPDATE_DOCKER_KEY" and len(value)<24:
                raise ValueError("更新密钥长度不足")
            if key=="TASKHUB_HOST":
                try:
                    ipaddress.IPv4Address(value)
                except ValueError:
                    raise ValueError("请填写 IPv4 地址") from None
            if key=="TASKHUB_DB_BACKEND" and value not in ("mysql","sqlite"):
                raise ValueError("请选择 MySQL 或 SQLite")
            if key.endswith("_URL"):
                url = urlsplit(value)
                if not url.hostname or url.scheme not in (("redis","rediss") if key.endswith("REDIS_URL") else ("https","http")):
                    raise ValueError("服务地址格式错误")
                if not key.endswith("REDIS_URL") and (url.username or url.query or url.fragment):
                    raise ValueError("服务地址不能携带凭据或参数")
            if key in ("TASKHUB_TOKEN","TASKHUB_JWT_SECRET") and (len(value.strip())<32 or value.strip()!=value):
                raise ValueError("网关令牌和签名密钥至少需要 32 位，首尾不能留空")
            data[key] = value
        if _FILE.name=="server.json" and (_FILE.parent/"initialized").exists():
            # 安装版不能通过清空存储类型触发从系统配置意外选择另一数据库。
            data.setdefault("TASKHUB_DB_BACKEND","sqlite")
        _FILE.parent.mkdir(parents=True,exist_ok=True)
        with NamedTemporaryFile("w",encoding="utf8",dir=_FILE.parent,delete=False) as f:
            json.dump(data,f)
        Path(f.name).replace(_FILE)

