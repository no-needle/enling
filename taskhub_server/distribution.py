"""分发与本机发布共用存储。独立服务不加载调度、账号或设备管理模块。"""
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from hmac import compare_digest
from pathlib import Path
from zipfile import BadZipFile
from fastapi import APIRouter, Depends, Header, HTTPException, Response
import enling_plugins as pkg

market = APIRouter(prefix="/api/plugins/market")


@contextmanager
def database():
    # 包与发布记录同事务保存，版本唯一约束防止同名包静默覆盖。
    folder = Path(os.getenv("ENLING_MARKET_DIR") or Path.home() / ".enling/market")
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "market.db", timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS artifacts(
                kind TEXT NOT NULL, name TEXT NOT NULL, version TEXT NOT NULL, sha TEXT UNIQUE NOT NULL,
                data BLOB NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(kind,name,version));
              CREATE TABLE IF NOT EXISTS application_targets(
                device TEXT NOT NULL, name TEXT NOT NULL, sha TEXT NOT NULL, profile TEXT NOT NULL,
                state TEXT NOT NULL, PRIMARY KEY(device,name));
              CREATE TABLE IF NOT EXISTS releases(
                id TEXT, version TEXT, name TEXT, sha TEXT UNIQUE, data BLOB, PRIMARY KEY(id,version));
              CREATE TABLE IF NOT EXISTS suites(
                name TEXT NOT NULL, version TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
                manifest TEXT NOT NULL, PRIMARY KEY(name,version));
              CREATE TABLE IF NOT EXISTS targets(
                device TEXT, id TEXT, sha TEXT, state TEXT, PRIMARY KEY(device,id));
              CREATE TABLE IF NOT EXISTS receipts(device TEXT, sha TEXT, seen INTEGER, PRIMARY KEY(device,sha));
            """)
            yield db
    finally:
        db.close()


def publish(data):
    if len(data) > pkg.LIMIT:
        raise HTTPException(413, "安装包超过 4 MB")
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "upload"
            path.write_bytes(data)
            meta = pkg.inspect_package(path)
    except (BadZipFile, ValueError, SyntaxError, KeyError, TypeError, RuntimeError, EOFError) as exc:
        raise HTTPException(400, "无效的插件包或入口") from exc
    sha = pkg.digest(data)
    with database() as db:
        db.execute("INSERT OR IGNORE INTO releases VALUES(?,?,?,?,?)",
                   (meta["id"], meta["version"], str(meta.get("name", meta["id"]))[:100], sha, data))
        if not db.execute("SELECT 1 FROM releases WHERE sha=?", (sha,)).fetchone():
            raise HTTPException(409, "此版本已有不同内容，请升级版本号")
    return {"sha": sha}


def releases(db):
    return [dict(r) for r in db.execute("SELECT id,version,name,sha FROM releases ORDER BY rowid DESC")]


def authorized(x_enterprise_key: str = Header(default="")):
    # 每家企业使用独立密钥及应用白名单。禁用授权只限制后续下载。
    for item in json.loads(os.getenv("ENLING_MARKET_GRANTS") or "{}").values():
        key = item["key"]
        if len(key) >= 32 and compare_digest(key.encode(), x_enterprise_key.encode()):
            return set(item["apps"])
    raise HTTPException(403, "未获得企业授权")


@market.get("/catalog")
def catalog(allowed=Depends(authorized)):
    with database() as db:
        return [row for row in releases(db) if row["id"] in allowed]


@market.get("/download")
def fetch_package(sha: str, allowed=Depends(authorized)):
    with database() as db:
        row = db.execute("SELECT id,data FROM releases WHERE sha=?", (sha,)).fetchone()
        if not row or row["id"] not in allowed:
            raise HTTPException(403, "无权下载此应用")
        return Response(row["data"], media_type="application/octet-stream")



if __name__ == "__main__":
    # 发布命令只允许读取服务器本地经过签名审核的包。
    import sys
    if not os.getenv("ENLING_PLUGIN_PUBLIC_KEY"):
        raise SystemExit("请先配置发布公钥")
    for name in sys.argv[1:]:
        print(publish(Path(name).read_bytes())["sha"])
