"""仅供官网容器调用的运营接口，不在公网下载服务挂载。"""
from hmac import compare_digest
import os
import time
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from .distribution import database, releases, publish, pkg


def authenticate(x_service_token: str = Header(default="")):
    expected = os.getenv("ENLING_OPS_TOKEN", "")
    if len(expected) < 32 or not compare_digest(expected.encode(), x_service_token.encode()):
        raise HTTPException(403, "拒绝访问")


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(authenticate)])


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS app_access(
        account TEXT, plugin TEXT, expires INTEGER, changed INTEGER, PRIMARY KEY(account,plugin))""")
    db.execute("""CREATE TABLE IF NOT EXISTS access_log(
        account TEXT, plugin TEXT, expires INTEGER, changed INTEGER)""")


@app.get("/inventory")
def inventory():
    with database() as db:
        setup(db)
        return {"items": releases(db), "grants": [dict(r) for r in db.execute("SELECT * FROM app_access")]}


class Change(BaseModel):
    account: str
    plugin: str
    days: int


@app.post("/grant")
def grant(body: Change):
    # 期限以服务器时间为准，0 表示长期，-1 表示撤销。
    if not body.account or body.days not in (-1, 0, 7, 14, 30, 90, 365):
        raise HTTPException(400, "授权参数无效")
    now = int(time.time())
    with database() as db:
        setup(db)
        if not db.execute("SELECT 1 FROM releases WHERE id=?", (body.plugin,)).fetchone():
            raise HTTPException(404, "应用不存在")
        values = (body.account, body.plugin, now + body.days * 86400 if body.days > 0 else body.days, now)
        db.execute("INSERT OR REPLACE INTO app_access VALUES(?,?,?,?)", values)
        db.execute("INSERT INTO access_log VALUES(?,?,?,?)", values)
    return {"ok": True}


@app.get("/catalog")
def catalog(account: str):
    with database() as db:
        setup(db)
        return [dict(row) for row in db.execute("""SELECT r.id,r.name,r.version,r.sha,a.expires
          FROM releases r JOIN app_access a ON a.plugin=r.id
          WHERE a.account=? AND (a.expires=0 OR a.expires>?) ORDER BY r.rowid DESC""",
          (account,int(time.time())))]


@app.get("/download")
def download(account: str, sha: str):
    # 每次下载再次检查授权，即使用户保留旧链接也不能绕过到期时间。
    with database() as db:
        setup(db)
        row = db.execute("""SELECT r.data FROM releases r JOIN app_access a ON a.plugin=r.id
          WHERE r.sha=? AND a.account=? AND (a.expires=0 OR a.expires>?)""",
          (sha,account,int(time.time()))).fetchone()
        if not row:
            raise HTTPException(403,"应用未授权或授权已过期")
        return Response(row["data"],media_type="application/octet-stream")


@app.post("/publish")
async def upload(request: Request):
    if not os.getenv("ENLING_PLUGIN_PUBLIC_KEY"):
        raise HTTPException(503, "未配置签名信任")
    data = bytearray()
    async for chunk in request.stream():
        if len(data)+len(chunk)>pkg.LIMIT:
            raise HTTPException(413,"超过安装包大小限制")
        data.extend(chunk)
    try:
        return await run_in_threadpool(publish, bytes(data))
    except (HTTPException, AttributeError) as exc:
        if isinstance(exc, HTTPException) and exc.status_code == 409:
            raise
        raise HTTPException(400,"安装包无效或发布签名不匹配") from exc
