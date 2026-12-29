"""助手商品审批的内部约束。预检和派发共用业务摘要，审批依据只从网关数据库读取。"""

import hashlib  # 用 SHA-256 标识规范化的商品内容，无需在审批表复制附件和原始业务对象。
import json  # 固定字段顺序，使相同 JSON 对象不受传输键顺序影响。
from decimal import Decimal, InvalidOperation  # 比较各规格的十进制金额，避免按字符串排序。


def _snapshot(product, record_id):
    """不允许根据审批目标回填缺失的飞书字段。预检和正式准备必须各自证明来源一致。"""
    if not isinstance(product, dict) or product.get("记录id") != record_id:
        raise ValueError("商品编号与审批记录不一致")
    if (not product.get("销售店铺") or not product.get("销售渠道") or product.get("上架状态") != "待上架"
            or str(product.get("商品ID") or "").strip() or not product.get("上架属性")
            or not isinstance(product.get("规格模板_list"), (dict, list)) or not product["规格模板_list"]):
        raise ValueError("商品归属、待上架状态、规格或属性不完整，或已有商品 ID")
    # 两次读取的队列编号不同，不能纳入比对。其他业务内容发生变化时一律重新核对。
    data = {k: v for k, v in product.items() if k != "_queue"}
    # 只有具备稳定飞书文件标识的附件允许忽略临时下载地址；没有标识时保留原字段。
    for field in ("素材附件", "其他图片"):
        if isinstance(data.get(field), list):
            data[field] = [
                {k: v for k, v in item.items() if k not in ("tmp_url", "tmp_download_url")}
                if isinstance(item, dict) and str(item.get("file_token") or "").strip() else item
                for item in data[field]
            ]
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    fields = ("记录id", "销售渠道", "销售店铺", "上架状态", "链接编号", "销售产品", "产品短标题",
              "链接长标题", "完整类目", "渠道类目", "价格", "销售价格", "品牌")
    summary = {k: data[k] for k in fields if isinstance(data.get(k), (str, int, float))}
    # domains.product.spec_process 实际返回以展示名为键的字典，同时兼容旧数组回执。
    specs = data["规格模板_list"]
    rows = list(specs.values()) if isinstance(specs, dict) else specs
    if not all(isinstance(item, dict) for item in rows):
        raise ValueError("商品规格结构不完整")
    rows = [item for item in rows if str(item.get("是否上架", "是")).lower() not in ("否", "false", "0")]
    if not rows:
        raise ValueError("没有可上架的规格")
    summary["规格数"] = len(rows)
    prices = []
    for index, item in enumerate(rows, 1):
        try:
            price = Decimal(str(item.get("价格", data.get("价格"))))
        except InvalidOperation:
            price = None
        if price is None or not price.is_finite() or price <= 0:
            raise ValueError(f"第 {index} 个启用规格价格无效，请修正飞书规格表后重新预检")
        prices.append(price)
    summary["规格价格范围"] = f"{min(prices)} 至 {max(prices)}"
    summary["摘要"] = hashlib.sha256(raw.encode("utf8")).hexdigest()
    return summary


def _failed_before_publish(conn, tid):
    """仅在准备失败且没有任何派发凭证时允许新审批接管。缺失历史不能证明未提交。"""
    row = conn.execute("SELECT t.status,t.payload_json,o.publish_id FROM dispatch_tasks t "
                       "LEFT JOIN agent_operations o ON o.prepare_id=t.task_id WHERE t.task_id=?", (tid,)).fetchone()
    return bool(row and row["status"] == "失败" and not row["publish_id"]
                and not json.loads(row["payload_json"]).get("downstream_task_id"))


def _reserve(conn, tid, shop_key, record_id):
    """调用者已持有调度写锁。一个商品在同一店铺同时只能有一个获准派发的准备节点。"""
    args = ("doudian_publish", shop_key, record_id)
    old = conn.execute("SELECT * FROM agent_operations WHERE job=? AND shop_key=? AND record_id=?", args).fetchone()
    if old:
        if old["publish_id"]:
            raise ValueError("商品已有正式派发记录，请核对原任务")
        if old["prepare_id"] == tid:
            return
        if not _failed_before_publish(conn, old["prepare_id"]):
            raise ValueError("商品已有未结审批流程")
        conn.execute("UPDATE agent_operations SET prepare_id=? WHERE prepare_id=? AND publish_id IS NULL",
                     (tid, old["prepare_id"]))
    else:
        conn.execute("INSERT INTO agent_operations(job,shop_key,record_id,prepare_id) VALUES(?,?,?,?)",
                     (*args, tid))


def _check_delivery(conn, tid, target, value):
    """旧的已排队 AI 任务没有可信商品快照，不能自动沿用旧审批。普通任务保留原行为。"""
    row = conn.execute("SELECT a.decision FROM agent_drafts d LEFT JOIN agent_approvals a "
                       "ON d.draft_id=a.draft_id WHERE d.task_id=?", (tid,)).fetchone()
    if not row:
        return
    if not row["decision"]:
        raise ValueError("旧审批缺少商品快照，请重新预检")
    decision = json.loads(row["decision"])
    dest = decision["target"]
    payload = target["payload"]
    if (target["job"] != "doudian_publish" or payload.get("do_submit") is not True
            or target["shop_key"] != dest["shop_key"] or target["account_name"] != dest["account_name"]
            or payload.get("shop") != dest["shop"] or payload.get("channel") != dest["channel"]
            or payload.get("record_id") != decision["preview"]["record_id"]):
        raise ValueError("派发目标与审批不一致")
    if _snapshot(value, payload["record_id"]) != decision["preview"]["product"]:
        raise ValueError("商品内容已变化，请重新预检并审批")
    # 升级前的审批可能还没有归属行。可补建空缺，但旧回执绝不能夺回其他审批的归属。
    owner = conn.execute("SELECT prepare_id FROM agent_operations WHERE job=? AND shop_key=? AND record_id=?",
                         (target["job"], target["shop_key"], payload["record_id"])).fetchone()
    if owner and owner["prepare_id"] != tid:
        raise ValueError("旧审批已被替代")
    _reserve(conn, tid, target["shop_key"], payload["record_id"])
    return True
