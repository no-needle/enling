"""影刀 process2 的单次链接裂变。按模板和店铺保存写入回执，避免跨 Worker 重跑时重复发布。"""

import hashlib  # 用固定长度摘要作为数据库锁名和回执键，不在锁名中暴露表凭据。
import os  # 仅读取部署环境提供的表和网关配置。
import re  # 限制飞书路径参数和筛选公式的输入字符。
import time  # 只在飞书单条读取出现临时错误时退避。
from urllib.error import HTTPError  # 区分网关明确拒绝和网络中断导致的结果未知。

from domains.product.settings import product_settings
from requests import exceptions  # 飞书客户端使用 requests，HTTP 异常中仍可读取业务码。

from taskhub_core.runlog import get_logger
from domains.product.prepare import describe_prepare_error
from taskhub_db import MysqlClient
from taskhub_feishu.auth import FeishuApiError
from taskhub_feishu.bitable import BitableClient
from taskhub_gateway.client import TaskHubClient, TaskHubError
from taskhub_gateway.lease import ensure_lease
from domains.product.load import get_text

JOB_NAME = "feishu_link_split"
_TEMPLATE = "tblOnbcx6xt99Nbo"
_DETAIL = "tblHTAV9ejOGUVkk"
_CHANNEL = "tbl9cpNHDEMtMhXJ"
_SHOP = "tblPLtX6VTLaDBt5"
_MATERIAL = "tbleNuZSW2NPh5CL"


class _Invalid(ValueError):
    """只有确定的业务错误才更新模板，网络异常留在创建中以便恢复。"""


def _ids(value):
    # 飞书关联字段可能分成多个文本块，不能只取第一块的 record_ids。
    ids = []
    for part in value or []:
        ids.extend(part.get("record_ids", []) if isinstance(part, dict) else [part])
    if any(not isinstance(i, str) or not re.fullmatch(r"rec[a-zA-Z0-9]+", i) for i in ids):
        raise _Invalid("关联记录编号无效")
    return list(dict.fromkeys(ids))


def _text(value):
    return str(get_text(value) or "").strip()


def _fields(client, base, table, rid):
    """只重试无写入副作用的单条查询，保留已入队明细的回执。"""
    for attempt, delay in enumerate((2, 5, 10, None), 1):
        try:
            return client.get_record(base, table, rid)["record"]["fields"]
        except (exceptions.RequestException, TimeoutError, FeishuApiError) as exc:
            # 公共客户端先检查 HTTP 状态，400 的业务码需要从原响应读取。
            # 不打印响应正文或 URL，避免把表凭据和业务内容写入日志。
            response = getattr(exc, "response", None)
            status = response.status_code if response is not None else None
            code = getattr(exc, "code", None)
            if response is not None:
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        code = body.get("code")
                except ValueError:
                    pass
            code = str(code) if str(code).isdecimal() else ""
            transient, _ = describe_prepare_error(FeishuApiError("", code=code) if code else exc)
            # 刚创建的明细可能短时间查不到。仅明细允许对记录缺失和无业务码的 400 补读。
            if status is not None and status != 400:
                transient = status in (408, 429) or 500 <= status < 600
            elif table == _DETAIL and (code == "1254043" or (status == 400 and not code)):
                transient = True
            reason = f"HTTP {status}" if status else type(exc).__name__
            if code:
                reason += f"，业务码 {code}"
            if code == "1254043":
                reason += "，记录不存在或暂不可见"
            if not (transient or isinstance(exc, TimeoutError)) or delay is None:
                raise RuntimeError(f"飞书读取记录 {rid} 失败（{reason}，共尝试 {attempt} 次）") from None
            get_logger(JOB_NAME).warning("步骤:读取记录 %s 第 %d 次失败（%s），%d 秒后重试",
                                         rid, attempt, reason, delay)
            time.sleep(delay)
            ensure_lease()


def _skip_note(skipped):
    """飞书沿用异常说明列，大批次只列前十家，完整清单保留在任务输出。"""
    if not skipped:
        return ""
    details = "、".join(f"{item['shop']}（{item['reason']}）" for item in skipped[:10])
    return f"跳过 {len(skipped)} 家店铺：" + details + ("等" if len(skipped) > 10 else "")


def _plan(client, base, rid, src):
    shops = _ids(src.get("销售店铺"))
    channels = _ids(src.get("销售渠道"))
    creator = (src.get("创建人员") or [{}])[0].get("id")
    if not shops or len(channels) != 1 or not creator:
        raise _Invalid("请核对销售店铺、唯一销售渠道和创建人员")
    channel = _text(_fields(client, base, _CHANNEL, channels[0]).get("渠道名称"))
    if channel not in _PUBLISH:
        raise _Invalid("当前渠道未配置 恩零 上架应用")
    skipped, names = [], {}
    for sid in shops:
        shop = _fields(client, base, _SHOP, sid)
        # 模板只提供一套渠道属性。按店铺关联 ID 过滤，避免跨渠道同名店互相影响。
        name = _text(shop.get("店铺名称"))
        if _ids(shop.get("渠道")) != channels:
            skipped.append({"shop": name or sid, "reason": "渠道不符"})
            continue
        # 每家店独立授权，甲店的店长不能借同批模板为乙店创建上架任务。
        if not any(p.get("id") == creator for role in ("店长", "上架测试_运营")
                   for p in shop.get(role) or []):
            skipped.append({"shop": name or sid, "reason": "无权限"})
            continue
        if not name or name in names.values():
            raise _Invalid("店铺名称为空或重复")
        names[sid] = name
    if not names:
        raise _Invalid("没有符合条件的店铺。" + _skip_note(skipped))
    common = {"销售渠道": channels, "模板编号": [rid], "创建人员": [{"id": creator}], "上架状态": "待上架"}
    for key in ("销售产品", "规格模版", "渠道类目", "选择素材"):
        common[key] = _ids(src.get(key))
    for key in ("属性模版名称", "品牌", "链接长标题", "产品短标题"):
        common[key] = _text(src.get(key))
    missing = [k for k, v in common.items() if not v and k != "选择素材"]
    if missing:
        raise _Invalid("缺少模板字段 " + "、".join(missing))
    material = common["选择素材"]
    pics = _fields(client, base, _MATERIAL, material[0]).get("素材主图（1:1）") if material else []
    common["素材主图"] = [{"file_token": p["file_token"]} for p in pics or [] if p.get("file_token")]
    return channel, names, common, skipped


class _Receipts:
    """复用同步回执表。外部调用前先提交占位，超时后不能凭异常判断写入失败。"""

    def __init__(self, conn, cur, key):
        self.conn, self.cur, self.key = conn, cur, key

    def read(self, sid):
        self.cur.execute("SELECT status,target_record_id,task_id FROM collect_sync_records "
                         "WHERE target_type='link_split' AND target_key=%s AND business_key_hash=%s",
                         (self.key, hashlib.sha256(sid.encode()).digest()))
        return self.cur.fetchone() or {}

    def save(self, sid, status, detail=None, task=None, *, refused=False):
        ensure_lease()
        args = (self.key, hashlib.sha256(sid.encode()).digest())
        if status == "creating":
            self.cur.execute("INSERT INTO collect_sync_records(target_type,target_key,business_key_hash,status) "
                             "VALUES('link_split',%s,%s,'creating')", args)
        else:
            previous = {"created": "creating", "sending": "created", "complete": "sending"}[status]
            if refused:
                previous = "sending"
            self.cur.execute("UPDATE collect_sync_records SET status=%s,target_record_id=%s,task_id=%s,"
                             "synced_at=IF(%s='complete',NOW(),NULL) WHERE target_type='link_split' "
                             "AND target_key=%s AND business_key_hash=%s AND status=%s",
                             (status, detail, task, status, *args, previous))
            if self.cur.rowcount != 1:
                raise RuntimeError("裂变回执状态发生变化，请重新核对")
        self.conn.commit()


def _existing(client, base, rid, src):
    # 自动编号是关联字段的展示值，最终仍用模板和店铺的真实 ID 双重核对。
    number = _text(src.get("模板编号"))
    if not re.fullmatch(r"[\w-]+", number):
        raise RuntimeError("新增结果未知，缺少有效模板编号，请核对链接明细")
    rows = client.list_records(base, _DETAIL, filter=f'CurrentValue.[模板编号] = "{number}"', max_pages=None)
    hits = {}
    for row in rows:
        if _ids(row["fields"].get("模板编号")) != [rid]:
            continue
        shops = _ids(row["fields"].get("销售店铺"))
        if len(shops) != 1 or shops[0] in hits:
            raise RuntimeError("模板存在店铺不唯一的明细，请人工核对")
        hits[shops[0]] = row["record_id"]
    return hits


# 与管理端支持飞书准备的应用保持一致，不能用飞书文本指定任意 Worker 脚本。
_PUBLISH = {"拼多多": "pdd_publish", "抖音": "doudian_publish", "天猫": "tmall_publish"}


def _gateway():
    gateway = TaskHubClient(default_timeout=15)
    if not gateway.token:
        raise ValueError("请配置 TASKHUB_TOKEN")
    return gateway


def _dispatch(gateway, ref, fields, recovering, lease=None):
    if lease:
        # 调度任务走与续租相同的 Worker 通道，服务端根据租约关联工作流。
        # 回执不明时只要求查询，不能因网络超时再次上架。
        ensure_lease()
        result = gateway._call("POST", "/dispatch/link-split", body={
            **lease, **ref, "account_name": _text(fields.get("店铺账号")), "lookup_only": recovering,
        })
        if not result or not result.get("task_id"):
            raise RuntimeError("未收到准备任务编号，请核对队列")
        return result["task_id"]
    # 本地命令行没有调度租约，仍使用原管理接口。
    path = "/api/admin/dispatch-tasks"
    # 由 Server 解析渠道和店名、校验账号并绑定登录设备。空账号沿用当前目录的选账号规则。
    body = {"job": _PUBLISH[ref["channel"]], "schedule_type": "immediate", "prepare_feishu": True,
            "account_name": _text(fields.get("店铺账号")), "payload": ref}
    if recovering:
        # 首次返回的是准备任务编号。即使已生成上架子任务，也只按父任务的 source 回查。
        result = gateway._call("GET", path, params={"q": ref["record_id"], "job": "feishu_prepare_product"})
        hits = []
        for row in (result or {}).get("items", []):
            source = (row.get("payload") or {}).get("source") or {}
            if all(source.get(k) == v for k, v in ref.items()):
                hits.append(row.get("task_id"))
        if len(hits) == 1 and hits[0] and not result.get("has_more"):
            return hits[0]
        raise RuntimeError("派发回执未知，请核对队列 " + ref["link_no"])
    ensure_lease()
    result = gateway._call("POST", path, body=body)
    if not result or not result.get("task_id"):
        raise RuntimeError("网关没有返回任务编号，请核对队列")
    return result["task_id"]


def _confirm_created(client, base, rid, note):
    """影刀 process2 第 73 步更新原模板。只核对该记录，避免把网络超时当成未写入。"""

    ensure_lease()
    try:
        client.update_record(base, _TEMPLATE, rid, {"状态": "已创建", "异常说明": note})
    except (exceptions.RequestException, TimeoutError, FeishuApiError):
        # 请求可能已经生效，先读回实际状态。租约异常不能被此分支吞掉。
        pass
    for delay in (0, 1, 2):
        if delay:
            time.sleep(delay)
        ensure_lease()
        # 读失败由 _fields 统一退避，外层仅等待状态同步，避免嵌套重试。
        status = _fields(client, base, _TEMPLATE, rid).get("状态")
        if status == "已创建":
            return
        if status != "创建中":
            break
    raise RuntimeError("下游任务已全部入队，未确认飞书原模板状态为已创建。请核对后重试，已派发的任务将复用回执")


def _execute(client, base, rid, ledger, lease=None):
    src = _fields(client, base, _TEMPLATE, rid)
    if src.get("状态") == "已创建":
        return {"ok": True, "record_id": rid, "skipped": True, "reason": "已创建"}
    if src.get("状态") == "创建异常":
        # 收到新的触发后才恢复异常模板。保留店铺回执，已创建的明细和下游任务继续复用。
        ensure_lease()
        client.update_record(base, _TEMPLATE, rid, {"状态": "创建中", "异常说明": ""})
    elif src.get("状态") != "创建中":
        raise ValueError("仅处理状态为创建中的模板")
    try:
        channel, names, common, skipped = _plan(client, base, rid, src)
    except _Invalid as exc:
        ensure_lease()
        client.update_record(base, _TEMPLATE, rid, {"状态": "创建异常", "异常说明": str(exc)})
        raise
    gateway = _gateway()
    receipts = {sid: ledger.read(sid) for sid in names}
    fresh = [sid for sid in names if not receipts[sid]]
    # 首次迁移也要检查影刀留下的记录。没有本系统回执时无法断定是否已派发。
    existing = _existing(client, base, rid, src) if fresh or any(
        r.get("status") == "creating" for r in receipts.values()) else {}
    if any(sid in existing for sid in fresh):
        raise RuntimeError("模板已有其他流程创建的明细，已阻止重复新增，请核对派发情况")
    for sid, receipt in receipts.items():
        if receipt.get("status") == "creating":
            if sid not in existing:
                raise RuntimeError("新增结果未知，未找到唯一明细，已阻止重复新增")
            ledger.save(sid, "created", existing[sid])
    # 飞书批量接口分块调用。按返回的关联店铺核对，不依赖返回顺序。
    for start in range(0, len(fresh), 500):
        part = fresh[start:start + 500]
        records = [{"fields": {**common, "销售店铺": [sid]}} for sid in part]
        for sid in part:
            ledger.save(sid, "creating")
        ensure_lease()
        result = client.batch_create_records(base, _DETAIL, records)
        pending = set(part)
        for row in result["records"]:
            fields = row.get("fields") or _fields(client, base, _DETAIL, row["record_id"])
            shops = _ids(fields.get("销售店铺"))
            if len(shops) != 1 or shops[0] not in pending:
                raise RuntimeError("飞书新增回执店铺不匹配，请核对明细")
            pending.remove(shops[0])
            ledger.save(shops[0], "created", row["record_id"])
        if pending:
            raise RuntimeError("飞书新增回执不完整，请核对明细")
    items = []
    for sid, name in names.items():
        receipt = ledger.read(sid)
        detail = receipt["target_record_id"]
        task = receipt.get("task_id")
        if receipt["status"] != "complete":
            fields = _fields(client, base, _DETAIL, detail)
            if (_ids(fields.get("模板编号")) != [rid] or _ids(fields.get("销售店铺")) != [sid]
                    or _ids(fields.get("销售渠道")) != common["销售渠道"]):
                raise RuntimeError("明细关联的模板、店铺或渠道发生变化")
            ref = {"channel": channel, "shop": name, "record_id": detail, "link_no": _text(fields.get("链接编号"))}
            recovering = receipt["status"] == "sending"
            if not ref["link_no"] or (not recovering and fields.get("上架状态") != "待上架"):
                raise RuntimeError("明细未生成链接编号或不在待上架状态，请核对后重试")
            if not recovering:
                ledger.save(sid, "sending", detail)
            try:
                task = _dispatch(gateway, ref, fields, recovering, lease)
            except TaskHubError as exc:
                # 只有新建请求明确被鉴权或入参校验拒绝，才允许修正账号后复用明细重发。
                cause = exc.__cause__
                if not recovering and isinstance(cause, HTTPError) and cause.code in (400, 401, 403, 404, 422):
                    ledger.save(sid, "created", detail, refused=True)
                raise
            ledger.save(sid, "complete", detail, task)
        items.append({"shop": name, "record_id": detail, "task_id": task})
    _confirm_created(client, base, rid, _skip_note(skipped))
    return {"ok": True, "record_id": rid, "状态": "已创建", "total": len(items), "items": items,
            "skipped_shops": skipped}


def run(payload):
    rid = str(payload.get("record_id") or payload.get("记录id") or "").strip()
    if payload.get("记录id") and str(payload["记录id"]).strip() != rid:
        raise ValueError("两个模板记录编号不一致")
    if not re.fullmatch(r"rec[a-zA-Z0-9]+", rid):
        raise ValueError("请传入模板 record_id 或记录id")

    # 领单后配置可能再次变化，执行前复核，错误只包含变量名。
    # 旧配置仅提取表标识，不将抖店账号导入当前任务。
    base = os.getenv("FEISHU_LINK_APP_TOKEN", "").strip() or product_settings()["APP_TOKEN"]
    required = ("MYSQL_COLLECTION_DATABASE", "MYSQL_HOST", "MYSQL_USER", "FEISHU_APP_ID",
                "FEISHU_APP_SECRET", "TASKHUB_TOKEN")
    missing = [key for key in required if not os.getenv(key, "").strip()]
    if not base:
        missing.append("FEISHU_LINK_APP_TOKEN 或 PRODUCT_FEISHU_APP_TOKEN")
    if missing:
        raise ValueError("飞书链接裂变缺少配置：" + "、".join(missing))
    database = os.environ["MYSQL_COLLECTION_DATABASE"].strip()
    client = BitableClient(app_id=os.environ["FEISHU_APP_ID"], app_secret=os.environ["FEISHU_APP_SECRET"])
    key = hashlib.sha256(f"{base}:{_TEMPLATE}:{rid}".encode()).hexdigest()
    with MysqlClient(database=database).connection() as (conn, cur):
        # MySQL 命名锁随专用连接关闭释放，跨事务保护同一模板的多次外部写入。
        cur.execute("SELECT GET_LOCK(%s,0) AS acquired", (key,))
        acquired = cur.fetchone()["acquired"]
        # MySQL 返回 0 才表示锁被其他执行占用，NULL 代表锁调用出错，不能误报成功。
        if acquired == 0:
            return {"ok": True, "record_id": rid, "skipped": True, "reason": "同一模板正在裂变"}
        if acquired != 1:
            raise RuntimeError("获取飞书模板裂变锁失败")
        try:
            return _execute(client, base, rid, _Receipts(conn, cur, key), payload.get("_split_lease"))
        except FeishuApiError as exc:
            raise RuntimeError(f"飞书链接裂变失败，业务码 {exc.code}") from None
