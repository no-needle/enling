"""拼多多单次自动发布编排。

先确认会话，再领取业务任务。队列只传飞书记录 ID，商品字段和本地素材
由飞书适配层准备。拼多多直传返回的 URL 由发布流水线写入 JSON 请求体。
"""

from __future__ import annotations

# json：解析飞书文本字段中显式保存的属性对象数组。
import json

# re：将类目 ID 文本按中英文逗号和空白拆开，保留平台要求的层级顺序。
import re

from common.taskhub import TaskHubClient, TaskHubError
from doudian.publish.feishu.load import shape_task_params_from_record
from doudian.publish.feishu.product import DEFAULT_FOLDERS, list_images
from pdd.login import probe_session
from pdd.queue import resolve_channel, resolve_consumer, resolve_shop

from .feishu import build_loader, flatten_field, load_record, load_spec_leaf, prepare_images
from .feishu import to_pdd_task_params, write_publish_result
from .pipeline import PublishError, _IMAGE_SUFFIXES


def _category_ids_from_map(fields):
    """飞书类目文本 → 本地映射里的 cat_ids；没配到或没填 ID 时返回空列表。

    尝试顺序：``完整类目``（``一级>二级>三级`` 取末级）→ ``渠道类目`` → ``三级类目``。
    """
    try:
        from pdd.category import cat_ids_for
    except Exception:  # noqa: BLE001 — 映射模块不可用就当作没配到
        return []
    for key in ("完整类目", "渠道类目", "三级类目", "类目"):
        text = flatten_field(fields.get(key))
        if not text:
            continue
        ids = cat_ids_for(text)
        if ids:
            return ids
    return []


def _prepare_record(record, record_id, *, asset_dir, bitable, loader=None):
    fields = record.get("fields") or {}
    product = shape_task_params_from_record(record)
    # 价格/库存在规格模版表，商品表没有价格列；loader 缺省时退回只有商品表字段
    spec = load_spec_leaf(loader, product) if loader is not None else {}
    params = to_pdd_task_params(product, fields=fields, spec=spec)
    params["记录id"] = record_id

    # 类目名称只用于展示。发布 JSON 需要平台的数字 ID，按飞书明确填写的顺序保留。
    category = fields.get("cat_ids") or fields.get("类目ID") or fields.get("cat_id")
    if not category:
        # 飞书「渠道类目」表只有文本（一级/二级/三级/渠道类目），没有数字 ID，
        # 所以用本地映射把「完整类目」末级名换成 cat_id/cat_ids（见 pdd/category.py）。
        category = _category_ids_from_map(fields)
        if not category:
            raise PublishError(
                "飞书商品缺少拼多多类目 ID，且本地类目映射里没有这一条："
                f"{flatten_field(fields.get('完整类目') or fields.get('渠道类目'))!r}；"
                "请在飞书补「类目ID」列，或把该末级类目的 cat_id 写进 "
                "pdd/data/category_map.json"
            )
    if not isinstance(category, list) or any(isinstance(item, dict) for item in category):
        category = re.split(r"[,，\s]+", str(flatten_field(category)).strip())
    try:
        params["cat_ids"] = [int(item) for item in category if item != ""]
        if fields.get("cat_id"):
            params["cat_id"] = int(flatten_field(fields["cat_id"]))
    except (ValueError, TypeError) as exc:
        raise PublishError("飞书类目 ID 必须为整数或按层级填写的整数列表") from exc
    if not any(item > 0 for item in params["cat_ids"]):
        raise PublishError("飞书商品缺少有效的拼多多类目 ID")

    for key in ("品牌属性pid", "商品描述", "goods_properties"):
        value = flatten_field(fields.get(key))
        if value not in (None, ""):
            if key == "goods_properties" and isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError as exc:
                    raise PublishError("飞书 goods_properties 必须是 JSON 数组") from exc
            if key == "goods_properties" and (
                not isinstance(value, list) or any(not isinstance(item, dict) for item in value)
            ):
                raise PublishError("飞书 goods_properties 必须是对象数组")
            params[key] = value

    root = prepare_images(product, work_dir=asset_dir, bitable=bitable).resolve()
    main = list_images(root / DEFAULT_FOLDERS["pc"])
    detail = list_images(root / DEFAULT_FOLDERS["detail"])
    # 已分类的素材按主图、详情图顺序上传，发布流水线据此给 gallery 分配类型。
    if not main or not detail:
        files = [path for path in sorted(root.rglob("*"))
                 if path.suffix.lower() in _IMAGE_SUFFIXES and path.is_file()]
        main = main or files[:1]
        detail = detail or [path for path in files if path not in main]
    if not main:
        raise PublishError("飞书素材中没有可上传的主图")
    params.pop("图片目录", None)
    params.pop("主图附件", None)
    params["主图"] = [str(path) for path in main]
    params["详情图"] = [str(path) for path in detail if path not in main]
    return params


def _run_once(data, *, client, login, options, publish, log):
    """处理显式商品或领取一条队列任务，返回发布报告及可选的队列确认结果。"""
    try:
        client.load_session()
    except (OSError, ValueError) as exc:
        raise PublishError("无法加载拼多多 Session") from exc
    if login.get("mode") == "skipped":
        # 跳过自动登录时仍发只读探测。平台明确掉线和网络异常分别反馈，均在取单前停止。
        probe = probe_session(client)
        if not probe["ok"]:
            status = "session_expired" if probe["expired"] else "session_probe_failed"
            return {"ok": False, "login": {"ok": False, "status": status}}
        login = {"ok": True, "status": "valid_local_only"}

    params = data.get("task_params")
    if params is not None and not isinstance(params, dict):
        raise PublishError("task_params 必须为 JSON 对象")
    record_id = str(data.get("record_id") or "").strip()
    formula = str(data.get("feishu_filter") or "").strip()
    from_queue = not (params or record_id or formula)
    task = None
    if from_queue:
        hub = TaskHubClient()
        task = hub.take_task(
            resolve_channel(data.get("channel")),
            resolve_shop(data.get("shop")),
            resolve_consumer(data.get("consumer")),
            wait_seconds=float(data.get("wait_seconds") or data.get("wait") or 5),
        )
        if task is None:
            return {"ok": True, "mode": "once", "count": 0, "login": login}
        record_id = str(task.get("record_id") or task.get("记录id") or "").strip()
        log.info("步骤:领取商品任务 task_id=%s record_id=%s", task.get("task_id"), record_id)

    loader = None
    try:
        if not params:
            if task is not None and not record_id:
                raise PublishError("商品任务缺少飞书 record_id")
            loader = build_loader(app_token=data.get("app_token"), table_id=data.get("table_id"))
            if not record_id:
                matches = loader.client.list_records(
                    loader.app_token, loader.product_table, filter=formula, page_size=1, max_pages=1
                )
                if not matches:
                    raise PublishError("飞书筛选未找到商品")
                record_id = str(matches[0]["record_id"])
            log.info("步骤:读取飞书商品并下载素材 record_id=%s", record_id)
            record = load_record(record_id, loader=loader)
            params = _prepare_record(record, record_id, asset_dir=options.asset_dir, bitable=loader.client, loader=loader)
        else:
            record_id = record_id or str(params.get("记录id") or params.get("record_id") or "")
        report = publish(params, options=options, client=client)
    except Exception as exc:
        if task is None:
            raise
        # 队列确认只传固定描述。异常原文可能带 HTTP 请求上下文。
        log.error("步骤:商品处理失败 task_id=%s error_type=%s", task.get("task_id"), type(exc).__name__)
        report = {"ok": False, "error": f"商品处理失败（{type(exc).__name__}）"}

    result = {"ok": bool(report.get("ok")), "report": report, "login": login,
              "goods_id": report.get("goods_id"), "feishu": None}
    update_feishu = data.get("update_feishu")
    if record_id and (update_feishu is None or update_feishu) and "submitted" in report:
        try:
            result["feishu"] = write_publish_result(
                record_id, report, loader=loader,
                app_token=data.get("app_token"), table_id=data.get("table_id"),
            )
        except Exception as exc:
            log.warning("步骤:回写飞书失败 error_type=%s", type(exc).__name__)
            result["feishu"] = {"ok": False}

    if task is not None:
        result.update(mode="once", count=1, task_id=task.get("task_id"), record_id=record_id)
        try:
            hub.ack_task(task, ok=result["ok"], error="" if result["ok"] else "商品处理失败")
            result["acknowledged"] = True
        except TaskHubError:
            # 保留已提交结果，避免确认响应丢失时在本进程再次发送发布请求。
            result["acknowledged"] = False
            result["ok"] = False
    return result
