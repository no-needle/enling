"""企业插件库。发布、授权下载与设备安装分开鉴权，不允许普通任务提交代码。"""
import json
import os
import sqlite3
import tempfile
import time
import io
from ..auth import require_perm
from contextlib import contextmanager
from hmac import compare_digest
from pathlib import Path
from zipfile import BadZipFile, ZipFile  # 只读签名归档的身份清单，服务端不执行客户代码。
import re  # 约束版本、应用标识和设备本机配置别名。

import requests
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
# Pydantic 在读库前验证套件大小与摘要格式，拒绝把运行参数当成模板持久化。
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import enling_plugins as pkg
from .managed_update import require_update_admin, require_token, _keys

admin = APIRouter(prefix="/api/admin/plugins", dependencies=[Depends(require_update_admin)])
worker = APIRouter(prefix="/api/plugins/device", dependencies=[Depends(require_token)])
from taskhub_server.distribution import database, market, publish, releases


@admin.post("/publish")
async def upload(request: Request):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > pkg.LIMIT:
            raise HTTPException(413, "安装包超过 4 MB")
        data.extend(chunk)
    return await run_in_threadpool(publish, bytes(data))


def devices():
    return sorted(k for k, v in _keys().items() if isinstance(v, str) and len(v) >= 24)


@admin.get("")
def overview():
    with database() as db:
        return {"items": releases(db), "devices": devices(),
                "targets": [dict(r) for r in db.execute("SELECT * FROM targets")]}


class Assignment(BaseModel):
    device: str
    sha: str


@admin.post("/assign")
def assign(body: Assignment):
    if body.device not in devices():
        raise HTTPException(400, "请先配置设备专用密钥")
    with database() as db:
        row = db.execute("SELECT id FROM releases WHERE sha=?", (body.sha,)).fetchone()
        if not row:
            raise HTTPException(404, "未找到对应版本")
        db.execute("DELETE FROM receipts WHERE device=? AND sha=?", (body.device, body.sha))
        db.execute("INSERT OR REPLACE INTO targets VALUES(?,?,?,?)",
                   (body.device, row["id"], body.sha, "等待设备"))
    return {"ok": True}


def identity(device: str, x_update_key: str = Header(default="")):
    key = _keys().get(device)
    if device not in devices() or not compare_digest(key.encode(), x_update_key.encode()):
        raise HTTPException(403, "设备认证失败")
    return device


@worker.get("/plan")
def plan(device=Depends(identity)):
    with database() as db:
        return [dict(r) for r in db.execute("""SELECT r.id,r.version,r.sha FROM targets t
          JOIN releases r ON t.sha=r.sha WHERE t.device=?""", (device,))]


@worker.get("/download")
def download(sha: str, device=Depends(identity)):
    with database() as db:
        row = db.execute("""SELECT data FROM releases JOIN targets USING(sha)
                           WHERE device=? AND sha=?""", (device, sha)).fetchone()
        if not row:
            raise HTTPException(404, "未分配该版本")
        return Response(row["data"], media_type="application/octet-stream")


@worker.post("/report")
def report(sha: str, ok: bool, device=Depends(identity)):
    # 迟到的回执不能覆盖新版本的状态。
    with database() as db:
        db.execute("INSERT OR REPLACE INTO receipts VALUES(?,?,?)",
                   (device, sha, int(time.time()) if ok else 0))
        db.execute("UPDATE targets SET state=? WHERE device=? AND sha=?",
                   ("已安装" if ok else "安装失败", device, sha))
    return {"ok": True}


def upstream(path):
    # 固定上游由部署人员指定，后台请求无法修改目标主机或读取企业密钥。
    url = os.getenv("ENLING_MARKET_URL", "").rstrip("/")
    key = os.getenv("ENLING_MARKET_KEY", "")
    if not url.startswith("https://") or len(key) < 32:
        raise HTTPException(400, "尚未配置官方中心地址或企业授权")
    try:
        with requests.get(url + "/api/plugins/market/" + path, headers={"X-Enterprise-Key": key},
                          timeout=20, allow_redirects=False, stream=True) as r:
            if r.status_code != 200:
                raise HTTPException(502, "中心拒绝访问，请核对企业授权")
            data = r.raw.read(pkg.LIMIT + 1, decode_content=True)
            if len(data) > pkg.LIMIT:
                raise HTTPException(413, "响应过大")
            return data
    except requests.RequestException as exc:
        raise HTTPException(502, "无法连接应用中心") from exc


@admin.get("/catalog")
def browse():
    return json.loads(upstream("catalog"))


@admin.post("/import/{sha}")
def import_release(sha: str):
    if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
        raise HTTPException(400, "摘要无效")
    data = upstream("download?sha=" + sha)
    if pkg.digest(data) != sha:
        raise HTTPException(400, "下载包与所选版本不一致")
    return publish(data)


def ready(device=None):
    # 只采用近期成功回执，版本切换后旧摘要不再参与派发。
    if not devices() or (device is not None and device not in devices()):
        return []
    with database() as db:
        rows = db.execute("""SELECT t.device,r.id,r.version,r.sha FROM targets t
            JOIN releases r ON r.sha=t.sha JOIN receipts c ON c.device=t.device AND c.sha=t.sha
            WHERE c.seen>=? AND t.state='已安装' AND (? IS NULL OR t.device=?)""",
            (int(time.time())-300,device,device))
        registered = set(devices())
        return [dict(r) for r in rows if r["device"] in registered]


forms_router = APIRouter(prefix="/api/plugins/market")


@forms_router.get("/forms/{job}", dependencies=[Depends(require_perm("dispatch:write"))])
def forms(job: str):
    result = {}
    with database() as db:
        for row in ready():
            if row["id"] != job:
                continue
            sha = row["sha"]
            if sha not in result:
                data = db.execute("SELECT data FROM releases WHERE sha=?", (sha,)).fetchone()["data"]
                with pkg.ZipFile(io.BytesIO(data)) as z:
                    fields = json.loads(z.read("manifest.json")).get("fields", [])
                result[sha] = dict(version=row["version"], fields=fields, devices=[])
            result[sha]["devices"].append(row["device"])
    return list(result.values())



class _SuiteStep(BaseModel, extra="forbid"):
    """只允许引用企业库中的包，不接受代码、凭据、下载地址或业务实参。"""

    sha: str = Field(pattern=r"^[a-f0-9]{64}$")
    after: list[int] = Field(default_factory=list, max_length=31)


class _Template(BaseModel, extra="forbid"):
    name: str = Field(min_length=1, max_length=80)
    steps: list[_SuiteStep] = Field(min_length=2, max_length=32)


class _Suite(BaseModel, extra="forbid"):
    name: str = Field(min_length=1, max_length=80)
    version: str = Field(pattern="^" + pkg.VERSION + "$")
    templates: list[_Template] = Field(min_length=1, max_length=12)


def _read_suite(db, digest):
    row = db.execute("SELECT manifest FROM suites WHERE digest=?", (digest,)).fetchone()
    if not row:
        raise HTTPException(404, "未找到套件版本")
    return json.loads(row["manifest"])


@admin.post("/suites")
def _publish_suite(body: _Suite):
    """在同一事务内固定包身份和依赖顺序，重复提交相同内容不增加新版本。"""
    manifest = body.model_dump()
    manifest["name"] = body.name.strip()
    names, packages = set(), {}
    if not manifest["name"]:
        raise HTTPException(400, "请填写套件名称")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        for template in manifest["templates"]:
            name = template["name"].strip()
            if not name or name in names:
                raise HTTPException(400, "模板名称不能为空或重复")
            names.add(name)
            template["name"] = name
            for number, step in enumerate(template["steps"], 1):
                after = step["after"]
                if len(set(after)) != len(after) or any(n < 1 or n >= number for n in after):
                    raise HTTPException(400, f"{name} 第 {number} 步的前置序号无效")
                row = db.execute("SELECT id,name,version,sha FROM releases WHERE sha=?", (step["sha"],)).fetchone()
                if not row:
                    raise HTTPException(409, f"{name} 第 {number} 步的安装包不在企业库")
                # 每台执行器的一个插件只有一个激活版本。跨模板同样不能引入相互冲突的版本。
                package = packages.setdefault(row["id"], dict(row))
                if package["sha"] != step["sha"]:
                    raise HTTPException(409, f"{row['name']} 在同一套件内引用了不同版本")
                step.update(job=row["id"], version=row["version"], after=sorted(after))
        manifest["packages"] = list(packages.values())
        data = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
        digest = pkg.digest(data.encode("utf8"))
        db.execute("INSERT OR IGNORE INTO suites VALUES(?,?,?,?)",
                   (manifest["name"], body.version, digest, data))
        if not db.execute("SELECT 1 FROM suites WHERE digest=?", (digest,)).fetchone():
            raise HTTPException(409, "同名套件版本已经发布，请提高版本号")
    return {"digest": digest}


@admin.get("/suites")
def _suites():
    with database() as db:
        return [dict(json.loads(r["manifest"]), digest=r["digest"])
                for r in db.execute("SELECT digest,manifest FROM suites ORDER BY rowid DESC")]


@admin.post("/suites/{digest}/install")
def _install_suite(digest: str, device: str):
    """原子更新目标清单。实际安装由空闲设备逐包执行，成功回执独立保留。"""
    if device not in devices():
        raise HTTPException(400, "请先配置设备专用密钥")
    changed = 0
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        for package in _read_suite(db, digest)["packages"]:
            job, sha = package["id"], package["sha"]
            target = db.execute("SELECT sha,state FROM targets WHERE device=? AND id=?", (device, job)).fetchone()
            if target and target["sha"] != sha:
                raise HTTPException(409, f"{package['name']} 已分配其他版本，请在企业库确认切换后重试")
            if not db.execute("SELECT 1 FROM releases WHERE id=? AND sha=?", (job, sha)).fetchone():
                raise HTTPException(409, "企业库缺少套件依赖，请恢复原安装包")
            if target and target["state"] != "安装失败":
                continue
            db.execute("DELETE FROM receipts WHERE device=? AND sha=?", (device, sha))
            db.execute("INSERT OR REPLACE INTO targets VALUES(?,?,?,?)", (device, job, sha, "等待设备"))
            changed += 1
    return {"assigned": changed}


@forms_router.get("/forms/templates/list", dependencies=[Depends(require_perm("dispatch:write"))])
def _templates():
    # 调度用户只读可执行的结构定义，不返回安装包内容或管理员的设备密钥。
    return [{"key": f"{suite['digest']}:{i}", "suite": suite["name"], "version": suite["version"], **template}
            for suite in _suites() for i, template in enumerate(suite["templates"])]


def _check_template(plan, installed):
    """客户端的禁用控件只作提示。服务端再次核对拓扑、版本和近期设备回执的摘要。"""
    digest, _, index = plan.template.partition(":")
    with database() as db:
        templates = _read_suite(db, digest)["templates"]
    if index not in {str(i) for i in range(len(templates))}:
        raise HTTPException(400, "模板编号无效")
    expected = templates[int(index)]["steps"]
    if len(expected) != len(plan.steps):
        raise HTTPException(409, "模板步骤数量不一致")
    for number, (locked, step) in enumerate(zip(expected, plan.steps), 1):
        if (locked["job"] != step.job or locked["after"] != step.after or
                locked["version"] != step.payload.get("_plugin_version")):
            raise HTTPException(409, f"步骤 {number} 与已发布模板不一致")
        if not any(r["sha"] == locked["sha"] and (not step.device or step.device == r["device"])
                   for r in installed):
            raise HTTPException(409, f"步骤 {number} 尚无设备确认安装所需版本")


@admin.post("/suites/{digest}/register", dependencies=[Depends(require_perm("app:write"))])
def _register_suite(request: Request, digest: str, device: str):
    # 安装与登记分属两个库。所有包回执齐全后才开启调度库事务，避免创建半套可见应用。
    from .. import store

    with database() as db:
        packages = _read_suite(db, digest)["packages"]
    confirmed = {item["sha"] for item in ready(device)}
    if not device or any(item["sha"] not in confirmed for item in packages):
        raise HTTPException(409, "请等待所选设备回报全部安装成功，再登记套件")
    hub = request.app.state.db
    count = 0
    with hub.lock, hub.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for item in packages:
            current = store.get_app_by_job(conn, item["id"])
            if current:
                if not current["enabled"]:
                    raise HTTPException(409, f"{item['name']} 已停用，请先由管理员确认启用")
                continue
            store.create_app(conn, job_name=item["id"], display_name=item["name"])
            count += 1
    return {"created": count}


@worker.get("/executor")
def _executor_release(device=Depends(identity)):
    # 下载位置只由部署管理员指定。没有配置时返回 204，旧部署不会触发更新。
    source = os.getenv("ENLING_EXECUTOR_RELEASE", "").strip()
    if not source:
        return Response(status_code=204)
    path = Path(source)
    if not path.is_file() or not os.getenv("ENLING_PLUGIN_PUBLIC_KEY"):
        raise HTTPException(503, "执行器发行包或验签公钥未配置")
    # 验证实际返回的字节，避免发布方替换文件时校验与下载读到不同版本。
    with path.open("rb") as stream:
        data = stream.read(pkg.LIMIT + 1)
    if len(data) > pkg.LIMIT:
        raise HTTPException(413, "执行器发行包超过大小限制")
    with tempfile.TemporaryDirectory() as folder:
        candidate = Path(folder) / "release.zip"
        candidate.write_bytes(data)
        try:
            pkg.runtime.verify(candidate)
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(503, "执行器发行包签名无效") from exc
    return Response(data, media_type="application/zip", headers={"Cache-Control": "private, no-store"})

# 独立应用与 SDK 共用企业发行库，但 SDK 只能由管理员下载，不能被当成任务下发。
_ARTIFACT_LIMIT = 32 * 1024 * 1024


def _artifact_identity(data):
    if not os.getenv("ENLING_PLUGIN_PUBLIC_KEY"):
        raise HTTPException(503, "请先配置企业发行公钥")
    try:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "release.zip"
            path.write_bytes(data)
            pkg.runtime.verify(path)
            with ZipFile(path) as archive:
                paths = archive.namelist()
                if len(paths) != len(set(paths)) or sum(i.file_size for i in archive.infolist()) > 128 * 1024 * 1024:
                    raise ValueError
                if "app.json" in paths:
                    item = json.loads(archive.read("app.json"))
                    name = item["app_id"]
                    if (not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", name) or name.startswith("plugin_")
                            or item.get("environment_scope") != "application" or item.get("protocol_version") != 1
                            or item.get("entrypoint") != f"applications.{name}.main:run"
                            or f"applications/{name}/main.py" not in paths):
                        raise ValueError
                    kind = "application"
                else:
                    key, = [key for key in paths if key.endswith(".dist-info/sdk.json")]
                    item = json.loads(archive.read(key))
                    name, kind = item["name"], "sdk"
                    if not re.fullmatch(r"taskhub-[a-z0-9-]+", name) or key != name.replace("-", "_") + "-" + item["version"] + ".dist-info/sdk.json":
                        raise ValueError
                if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", item["version"]):
                    raise ValueError
                return kind, name, item["version"]
    except (OSError, ValueError, BadZipFile, KeyError, TypeError, RuntimeError) as exc:
        raise HTTPException(400, "制品签名、身份或格式不正确") from exc


def _store_artifact(data):
    kind, name, version = _artifact_identity(data)
    sha = pkg.digest(data)
    with database() as db:
        db.execute("INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?,?,?)",
                   (kind, name, version, sha, data, int(time.time())))
        if not db.execute("SELECT 1 FROM artifacts WHERE sha=?", (sha,)).fetchone():
            raise HTTPException(409, "该版本已发布，请升级版本")
    return {"name": name, "version": version, "kind": kind, "sha": sha}


@admin.post("/artifacts")
async def _upload_artifact(request: Request):
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > _ARTIFACT_LIMIT:
            raise HTTPException(413, "制品超过 32 MB")
        content.extend(chunk)
    return await run_in_threadpool(_store_artifact, bytes(content))


@admin.get("/artifacts")
def _artifacts():
    with database() as db:
        return {"items": [dict(r) for r in db.execute("SELECT kind,name,version,sha,created FROM artifacts ORDER BY created DESC")],
                "targets": [dict(r) for r in db.execute("SELECT * FROM application_targets")]}


@admin.get("/artifacts/download")
def _admin_artifact(sha: str):
    with database() as db:
        row = db.execute("SELECT data FROM artifacts WHERE sha=?", (sha,)).fetchone()
        if not row:
            raise HTTPException(404, "未找到制品")
        return Response(row["data"], media_type="application/octet-stream")


class _ApplicationTarget(Assignment):
    # 只下发设备已有配置的名称，绝不在版本库或设备计划保存明文凭据。
    profile: str = Field(default="", max_length=64, pattern="^[a-zA-Z0-9_-]*$")


@admin.put("/artifacts/target")
def _bind_application(body: _ApplicationTarget):
    if body.device not in devices():
        raise HTTPException(400, "设备未授权")
    with database() as db:
        row = db.execute("SELECT name FROM artifacts WHERE sha=? AND kind='application'", (body.sha,)).fetchone()
        if not row:
            raise HTTPException(404, "应用版本不存在")
        db.execute("INSERT OR REPLACE INTO application_targets VALUES(?,?,?,?,?)",
                   (body.device, row["name"], body.sha, body.profile, "等待设备"))
    return {"ok": True}


@worker.get("/applications")
def _application_plan(device=Depends(identity)):
    with database() as db:
        return [dict(row) for row in db.execute("""SELECT t.name,a.version,t.sha,t.profile
            FROM application_targets t JOIN artifacts a ON a.sha=t.sha WHERE t.device=?""", (device,))]


@worker.get("/applications/download")
def _application_download(sha: str, device=Depends(identity)):
    with database() as db:
        row = db.execute("""SELECT a.data FROM application_targets t JOIN artifacts a ON t.sha=a.sha
                            WHERE t.device=? AND t.sha=?""", (device, sha)).fetchone()
        if not row:
            raise HTTPException(404, "设备未获该版本授权")
        return Response(row["data"], media_type="application/zip")


@worker.post("/applications/report")
def _application_report(sha: str, profile: str, ok: bool, device=Depends(identity)):
    with database() as db:
        db.execute("UPDATE application_targets SET state=? WHERE device=? AND sha=? AND profile=?",
                   ("已激活" if ok else "安装失败", device, sha, profile))
    return {"ok": True}
