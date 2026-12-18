# -*- coding: utf-8 -*-
"""飞书对接：**直接复用抖店已有的现成实现**，只做「抖店商品结构 → pdd task_params」的映射。

为什么这么写
------------
同一家公司、同一张「上架商品表」、同一批素材压缩包——抖店那套取数逻辑
（`doudian/publish/feishu/`，1821 行）已经把这些坑都趟过了：

| 能力 | 现成实现 | 说明 |
|------|----------|------|
| 多维表鉴权 + 读写 | `common.feishu.BitableClient` | 底层 REST，自动拿 tenant token |
| 读一条商品 + 属性模板 + 规格模板 | `doudian.publish.feishu.load.DoudianFeishuLoader.load_product_for_publish` | 返回「当前商品」dict（含 `上架属性`、`规格模板_list`） |
| 素材 zip 下载 + 解压 + 首图补齐 | `doudian.publish.feishu.assets.prepare_product_assets` | 落盘后回填 `资料文件夹地址` / `主图首图_电脑_路径` / `详情首图_路径` |
| 附件下载（需 Bearer） | `common.feishu.FeishuMediaClient` | assets 内部已用 |
| 回写上架状态 | `DoudianFeishuLoader.update_publish_status` | 写 `上架状态` / `商品ID` / `商品链接` / `上架时间` |

所以 pdd 这边**不再重复实现**取数逻辑，只做两件抖店没有的事：

1. **字段映射**：抖店商品 dict → pdd `task_params`（中文键，见 `pdd/publish/pipeline.py`）；
2. **价格/库存/重量**：`DoudianFeishuLoader` 不搬这几项，这里按字段名取出来换算。
   **价格只认 `售价元`（元，×100 得分）**；商品表里没有价格列，真身在规格模版表的
   「价格」「现货库存」，由 `load_spec_leaf` 按「规格模版」关联名捞回来灌进去。
   库存在商品表或规格表的「现货库存」，重量在「重量克」（克）。

环境变量
--------
优先 pdd 自己的键，缺了自动回落到抖店的（同一张表，通常不用重配）：

```
PDD_FEISHU_APP_TOKEN   → DOUDIAN_FEISHU_APP_TOKEN
PDD_FEISHU_PRODUCT_TABLE → DOUDIAN_FEISHU_PRODUCT_TABLE
PDD_FEISHU_SPEC_TABLE  → DOUDIAN_FEISHU_SPEC_TABLE
```

标准库 / 第三方依赖
------------------
- ``os``：读上面的环境变量。
- ``time``：回写「上架时间」用毫秒时间戳。
- ``pathlib``：素材目录。
- ``typing``：标注。
- ``common.feishu``：`BitableClient`（底层）、`FeishuApiError`（异常）。
"""

from __future__ import annotations

# math：判断价格是不是有限数。飞书公式列除零会产出 inf/nan，
#   math.isfinite(float("nan")) → False，用来提前挡掉，避免 int(nan) 抛 ValueError。
import math

# logging：素材下载/字段归一化失败时留痕（pipeline 按「步骤:」前缀过滤日志）。
import logging

# os：读 PDD_FEISHU_* / DOUDIAN_FEISHU_* 环境变量。
import os

# time：回写日期字段需要毫秒时间戳。
import time

# Path：素材落盘目录。
from pathlib import Path

# typing：飞书字段形态灵活，统一 Any。
from typing import Any, Iterable

# common.runlog.get_logger：步骤日志（与 apps/registry 同一套日志文件）
from common.runlog import get_logger

from common.feishu import BitableClient, FeishuApiError, FeishuMediaClient

__all__ = [
    "PddFeishuError",
    "build_loader",
    "flatten_field",
    "flatten_fields",
    "load_record",
    "load_spec_leaf",
    "load_task_params",
    "prepare_images",
    "to_pdd_task_params",
    "to_task_params",
    "write_publish_result",
]

# 优先 pdd 自己的键，回落抖店（同一张上架商品表）
_ENV_FALLBACK = {
    "app_token": ("PDD_FEISHU_APP_TOKEN", "DOUDIAN_FEISHU_APP_TOKEN"),
    "product_table": ("PDD_FEISHU_PRODUCT_TABLE", "DOUDIAN_FEISHU_TABLE_ID",
                      "DOUDIAN_FEISHU_PRODUCT_TABLE"),
    "spec_table": ("PDD_FEISHU_SPEC_TABLE", "DOUDIAN_FEISHU_SPEC_TABLE"),
}

# 回写字段名（与抖店表一致；字段不存在时只告警，不影响上架结论）
DEFAULT_RESULT_FIELDS: dict[str, str] = {
    "goods_id": "商品ID",
    "status": "上架状态",
    "result": "备注",
    "at": "上架时间",
}

# 价格字段：只认带「元」的显式键，值一律按元 ×100 换成「分」。
# 不再按「整数=分 / 小数=元」猜单位——飞书表里人工填的就是元（实测规格表
# 「价格」= 8.9 / 29.9 / 17.8），把 30 这种整数元当成 30 分就是 100 倍静默错价。
# 裸键（售价/价格/price）不再参与，避免两套口径互相打架。
_PRICE_KEY = "售价元"
_MARKET_KEY = "市场价元"

# 库存 / 重量
_QTY_KEYS = ("库存", "现货库存", "规格库存", "quantity")
_WEIGHT_KEYS = ("重量克", "sku_weight_g", "weight_g")


class PddFeishuError(Exception):
    """飞书取数/回写失败（缺配置 / 记录不存在 / 接口报错 / 素材缺失）。"""


def _pick_env(names: tuple[str, ...]) -> str:
    """按顺序取第一个非空环境变量。"""
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


def build_loader(
    *,
    app_token: str | None = None,
    table_id: str | None = None,
    spec_table: str | None = None,
    client: BitableClient | None = None,
):
    """构造抖店的飞书加载器（pdd 直接复用它的取数能力）。

    配置来源顺序：显式参数 → 环境变量（PDD_FEISHU_* 优先，回落 DOUDIAN_FEISHU_*）
    → ``doudian/.env``（同一张表，通常不用在 pdd 里重配一遍）。
    """
    from doudian.publish.feishu.load import DoudianFeishuLoader, FeishuLoadError

    # 兜底：还没加载 doudian 指纹配置时，把 doudian/.env 读进来（先根后包，不覆盖已有值）
    if not (app_token or _pick_env(_ENV_FALLBACK["app_token"])):
        try:
            from common.envload import load_envs

            load_envs("doudian")
        except Exception:  # noqa: BLE001 — 读不到就按缺配置处理，不影响其它路径
            pass

    token = (app_token or _pick_env(_ENV_FALLBACK["app_token"])).strip()
    table = (table_id or _pick_env(_ENV_FALLBACK["product_table"])).strip()
    spec = (spec_table or _pick_env(_ENV_FALLBACK["spec_table"])).strip()
    if not token or not table:
        raise PddFeishuError(
            "缺少多维表配置：请设 PDD_FEISHU_APP_TOKEN / PDD_FEISHU_PRODUCT_TABLE"
            "（或沿用 DOUDIAN_FEISHU_APP_TOKEN / DOUDIAN_FEISHU_TABLE_ID）"
        )
    if client is None:
        # 自建 BitableClient 而不是复用抖店默认（30s）：
        # 实测这台机器到 open.feishu.cn 偶尔要 30s+，默认超时会把整条队列任务判失败。
        # 时长可用 PDD_FEISHU_TIMEOUT_SEC 覆盖。
        aid = (os.getenv("FEISHU_APP_ID") or "").strip()
        secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
        if aid and secret:
            timeout = float((os.getenv("PDD_FEISHU_TIMEOUT_SEC") or "").strip() or 90)
            client = BitableClient(app_id=aid, app_secret=secret, timeout=timeout)
    try:
        return DoudianFeishuLoader(
            app_token=token,
            product_table=table,
            spec_table=spec or None,
            client=client,
        )
    except FeishuLoadError as exc:  # 缺 app_id/secret 等
        raise PddFeishuError(str(exc)) from exc


# ─────────────────────────────────────────────────── 字段拍平（直读场景用）


def flatten_field(value: Any) -> Any:
    """把飞书单个字段值拍平成 Python 原生值。

    只在**直接用 fields** 时才需要：走 `load_task_params` 的正常路径时，
    拍平已经由抖店的 loader 完成（`get_text` / `process_products`）。

    规则：文本分段数组 → 拼接；超链接/附件数组 → 取 link/url；标量原样。
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        if not value:
            return None
        if all(isinstance(item, str) for item in value):
            return "".join(value)
        if all(isinstance(item, dict) for item in value):
            for key in ("link", "url", "text", "name"):
                parts = [str(item.get(key)) for item in value if item.get(key)]
                if parts:
                    return parts[0] if key != "text" else "".join(parts)
            return [dict(item) for item in value]
        return value
    if isinstance(value, dict):
        for key in ("text", "link", "url", "value"):
            if value.get(key) not in (None, ""):
                return value[key]
        return value
    return value


def flatten_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """整条记录拍平，空值丢弃。"""
    out: dict[str, Any] = {}
    for key, value in (fields or {}).items():
        flat = flatten_field(value)
        if flat not in (None, "", [], {}):
            out[str(key)] = flat
    return out


# ─────────────────────────────────────────── 抖店商品 → pdd task_params


def _first(mapping: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """取第一个非空值（中文键优先）。"""
    for key in keys:
        value = mapping.get(key)
        if value not in (None, "", [], {}):
            return value
    return default


def _yuan_to_cents(value: Any) -> int:
    """「…元」字段的值 → 分：一律 ×100，只做四舍五入。

    为什么不推断单位：飞书表里人工填的价格本来就是元。一旦引入「整数当分」的
    猜测，``30``（元）会变成 30 分 = 0.3 元，错 100 倍且不报错。这里不做任何推断，
    单位由键名（``售价元``）承担。

    - ``None`` / ``""`` → 0（调用方据此判断"没填"）
    - 文本里的千分位逗号先去掉（``"2,990"`` → 2990.0）
    - ``nan`` / ``inf`` → 0：飞书公式列除零、或人手填了 nan，``int(nan)`` 会抛
      ``ValueError``、``int(inf)`` 会抛 ``OverflowError``，都在这里挡掉
    """
    flat = flatten_field(value)
    if flat in (None, ""):
        return 0
    try:
        number = float(str(flat).strip().replace(",", ""))
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number):  # NaN / +inf / -inf
        return 0
    return int(round(number * 100))


def _price_cents(fields: dict[str, Any]) -> int:
    """售价 → 分：**只认「售价元」一个键**，强制 ×100。

    来源可以是商品表那一列，也可以由调用方把规格模版表的「价格」灌进
    ``售价元`` 再传进来；口径始终只有一个：值是元，×100 得分。
    """
    return _yuan_to_cents(fields.get(_PRICE_KEY))


def _int_field(fields: dict[str, Any], keys: Iterable[str], default: int = 0) -> int:
    """按候选键取整数（飞书数字字段可能是 float）。"""
    for key in keys:
        value = flatten_field(fields.get(key))
        if value in (None, ""):
            continue
        try:
            return int(float(value))
        except (TypeError, ValueError):
            continue
    return default


def to_pdd_task_params(
    product: dict[str, Any],
    *,
    fields: dict[str, Any] | None = None,
    spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """抖店「当前商品」dict（+ 原始 fields）→ pdd `task_params`。

    映射关系（左：pdd pipeline 认的键；右：来源）
    --------------------------------------------
    | pdd | 来源 |
    |-----|------|
    | 商品标题 | `链接长标题`（没有就用 `产品短标题`）|
    | 产品短标题 | `产品短标题` |
    | 完整类目 | `完整类目`（形如 `A>B>C`，pdd 只按 `>` 分级）|
    | 品牌 | `品牌` |
    | 主图 / 详情图 | `主图首图_电脑_路径` / `详情首图_路径`（素材解压后的本地文件）|
    | 图片目录 | `资料文件夹地址`（pipeline 会扫这个目录取全部图）|
    | 售价 / 市场价 | 只认「售价元」/「市场价元」，按元 ×100 换分（`_price_cents`）|
    | 库存 / 重量克 | 飞书原始 `fields`，规格表叶子的「现货库存」也可顶上 |
    | 记录id | 商品记录 id |
    """
    raw = dict(fields or {})

    # 价格/库存的真身在规格模版表（商品表 76 个字段里没有这两列）。口径不变：
    # 「售价元」是元就 ×100 变分，「现货库存」是件数原样用；只补来源，不猜单位。
    spec = spec or {}
    if raw.get(_PRICE_KEY) in (None, "") and spec.get("价格") not in (None, ""):
        raw[_PRICE_KEY] = spec["价格"]
    if raw.get("现货库存") in (None, "") and spec.get("现货库存") not in (None, ""):
        raw["现货库存"] = spec["现货库存"]
    title = str(
        _first(product, "链接长标题", default=None)
        or _first(raw, "链接长标题", "商品标题", "标题", default="")
        or ""
    ).strip()
    tiny = str(_first(product, "产品短标题", default=None) or _first(raw, "产品短标题", default="") or "").strip()

    task: dict[str, Any] = {
        "商品标题": title,
        "产品短标题": tiny,
        "完整类目": str(_first(product, "完整类目", default=None) or _first(raw, "完整类目", default="") or ""),
        "品牌": flatten_field(_first(product, "品牌", default=None) or raw.get("品牌")),
        "售价": _price_cents(raw),
        "市场价": _market_cents(raw),
        "库存": _int_field(raw, _QTY_KEYS),
        "重量克": _int_field(raw, _WEIGHT_KEYS),
        "记录id": str(product.get("记录id") or raw.get("记录id") or ""),
    }

    # 素材：使用解压后的首图路径
    pc_first = str(product.get("主图首图_电脑_路径") or "").strip()
    detail_first = str(product.get("详情首图_路径") or "").strip()
    if pc_first:
        task["主图"] = [pc_first]
    if detail_first and detail_first != pc_first:
        task["详情图"] = [detail_first]

    asset_root = str(product.get("资料文件夹地址") or "").strip()
    if asset_root:
        task["图片目录"] = asset_root

    # 运费模板：pdd 要 cost_template_id；表里可能存了名称或 id
    cost_id = _int_field(raw, ("cost_template_id", "运费模板id"))
    if cost_id:
        task["cost_template_id"] = cost_id

    # 规格：抖店规格模板_list 结构不同，原样带过去供后续转换（当前 pdd 走单 SKU）
    if isinstance(product.get("规格模板_list"), dict):
        task["规格模板_list"] = product["规格模板_list"]

    return {k: v for k, v in task.items() if v not in (None, "", [], {})}


def _market_cents(fields: dict[str, Any]) -> int:
    """市场价 → 分：只认「市场价元」，同样强制 ×100；没填给 0（pdd 允许市场价为空）。

    与 ``_price_cents`` 共用 ``_yuan_to_cents``，避免两处各写一套单位判定。
    """
    return _yuan_to_cents(fields.get(_MARKET_KEY))


# 兼容旧名：早期版本叫 to_task_params，保留别名避免调用方/测试跟着改
to_task_params = to_pdd_task_params


# ─────────────────────────────────────────────────────── 素材（复用抖店）

class _ResumableMedia:
    """给 ``FeishuMediaClient`` 套一层「Range 断点续传」下载。

    为什么需要
    ----------
    飞书附件走网宿 CDN（``open.feishu.cn → w.cdngslb.com``），实测 12MB 素材 zip
    只有 ~23KB/s，且传到 1.8MB 会被掐断，requests 抛
    ``ChunkedEncodingError: IncompleteRead(...)``。原实现的两次
    ``except (Timeout, ConnectionError)`` **接不住** ``ChunkedEncodingError``
    （它在 requests 里是独立分支），于是「断一次 = 整单失败」，而且重试也是从 0 重下。

    这里只覆盖 ``download_file``：
    - 已下载 N 字节就带 ``Range: bytes=N-``，服务端回 **206** 时追加写，回 **200** 则从头写；
    - 断流不丢进度，指数退避后继续续传；
    - 每 2MB 打一行进度日志（吞吐/剩余），一眼分辨「慢」和「死」；
    - 总轮数 / 总时长兜底，避免无限挂住。

    其余属性用 ``__getattr__`` 委托给原 client，所以可以直接当 media 传进
    ``prepare_product_assets(media=...)``。
    """

    def __init__(
        self,
        inner: Any,
        *,
        max_rounds: int = 8,
        budget_sec: float = 1800.0,
        log_every_bytes: int = 2 * 1024 * 1024,
    ) -> None:
        self.inner = inner
        self.max_rounds = max(1, int(max_rounds))
        self.budget_sec = float(budget_sec)
        self.log_every_bytes = int(log_every_bytes)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def download_file(
        self,
        file_token: str,
        save_path: str | Path,
        extra_url: str | None = None,
    ) -> Path:
        import requests

        from common.feishu import FeishuApiError

        target = Path(save_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        token = (file_token or "").strip()
        if not token:
            raise FeishuApiError("file_token 为空")

        base = f"{self.inner.base_url}/open-apis/drive/v1/medias/{token}/download"
        urls = [base] + ([str(extra_url).strip()] if str(extra_url or "").strip() else [])
        headers = self.inner._auth_headers()
        timeout = self.inner.timeout

        started = time.time()
        last_err: BaseException | None = None
        next_log = self.log_every_bytes

        for round_no in range(1, self.max_rounds + 1):
            if time.time() - started > self.budget_sec:
                break
            pos = target.stat().st_size if target.is_file() else 0
            for url in urls:
                req_headers = dict(headers)
                if pos:
                    # 断点续传：只请求剩余字节
                    req_headers["Range"] = f"bytes={pos}-"
                try:
                    resp = self.inner.session.get(
                        url, headers=req_headers, timeout=timeout, stream=True
                    )
                except (requests.Timeout, requests.ConnectionError) as exc:
                    last_err = exc
                    continue

                if resp.status_code == 416:
                    # 已经下完（服务端认为区间越界）
                    resp.close()
                    return target
                if resp.status_code not in (200, 206):
                    # 不带 extra 的 URL 对某些附件会回 400，必须继续试下一个 URL
                    # （原实现也是这个策略：FeishuApiError → 换 url）。
                    detail = ""
                    try:
                        detail = resp.text[:200]
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        resp.close()
                    except Exception:  # noqa: BLE001
                        pass
                    last_err = FeishuApiError(
                        f"下载失败 HTTP {resp.status_code}: {url}",
                        body={"status": resp.status_code, "text": detail},
                    )
                    continue

                mode = "ab" if (resp.status_code == 206 and pos) else "wb"
                if mode == "wb":
                    pos = 0
                total = 0
                try:
                    total = int(resp.headers.get("Content-Length") or 0) + pos
                except (TypeError, ValueError):
                    total = 0

                # 写盘阶段：用 broken 标志区分「正常写完」和「中途断流」，
                # 不用 for/else——它和 with/try 混在一起极易写错（踩过语法错）。
                broken = False
                with target.open(mode) as fh:
                    try:
                        for chunk in resp.iter_content(chunk_size=256 * 1024):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            pos += len(chunk)
                            if pos >= next_log:
                                speed = pos / max(time.time() - started, 0.001) / 1024
                                pct = f"{pos / total * 100:.0f}%" if total else "?"
                                get_logger("pdd.publish.feishu").info(
                                    "步骤:素材下载中 %s/%s (%s) %.0fKB/s 第%s轮",
                                    f"{pos / 1048576:.1f}MB",
                                    f"{total / 1048576:.1f}MB" if total else "?",
                                    pct,
                                    speed,
                                    round_no,
                                )
                                next_log = pos + self.log_every_bytes
                    except Exception as exc:  # 断流最常见：ChunkedEncodingError / ProtocolError
                        last_err = exc
                        broken = True
                        get_logger("pdd.publish.feishu").warning(
                            "步骤:素材下载断流，%.1fMB 已落盘，准备续传: %s",
                            pos / 1048576,
                            type(exc).__name__,
                        )
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass

                if not broken and (not total or pos >= total):
                    # 写完整且字节数对上：收工
                    return target
                if not broken:
                    last_err = FeishuApiError(f"下载不完整 {pos}/{total}")
                break

            if round_no < self.max_rounds:
                time.sleep(min(2 * round_no, 8))

        raise FeishuApiError(
            f"下载失败（续传 {self.max_rounds} 轮仍未完成，已落盘 "
            f"{(target.stat().st_size if target.is_file() else 0) / 1048576:.1f}MB）: {last_err}"
        )


def _asset_work_dir(product: dict[str, Any]) -> Path:
    """素材解压目录：``pdd/.tmp/assets/<record_id>``，按商品隔离。

    为什么不共用一个 ``pdd/.tmp/assets``：抖店的 ``prepare_product_assets`` 一进来
    就 ``clear_dir(work)``，把目录内容全删掉再解压。多商品顺序跑时，第二条一开始
    准备就把第一条的图删了——若第一条的上架任务还在排队，轮到它时图已经不在。
    跨设备部署（准备在 A 机、上架在 B 机）更是直接找不到文件。

    record_id 取不到时退回 ``_unknown``：宁可无名商品堆在一个目录里，
    也不要退回根目录去清别人的图。
    """
    raw = str(product.get("记录id") or product.get("record_id") or "").strip()
    # 只保留字母数字与 -_，避免记录值里带路径分隔符穿出去。
    safe = "".join(ch for ch in raw if ch.isalnum() or ch in "-_") or "_unknown"
    return Path("pdd/.tmp/assets") / safe


def _iter_zip_attachment_names(product: dict[str, Any]) -> list[tuple[str, str]]:
    """收集「可能被当作素材 zip」的附件名 → ``[(字段名, name)]``。

    字段顺序对齐抖店 ``resolve_material_zip_attachment`` 的优先级：
    选择素材 → 其他图片 → 素材附件。注意 ``选择素材`` 是关联记录，真正的附件
    要运行时查产品素材表才拿得到，这一层看不到（只能靠抖店侧兜住）。
    """
    found: list[tuple[str, str]] = []

    def walk(node: Any, field: str) -> None:
        if isinstance(node, dict):
            name = node.get("name")
            if isinstance(name, str) and name.strip():
                found.append((field, name.strip()))
            for key, value in node.items():
                if key != "name":
                    walk(value, field)
        elif isinstance(node, list):
            for item in node:
                walk(item, field)

    for key in ("素材附件", "其他图片", "选择素材"):
        walk(product.get(key), key)
    return found


def _check_attachment_name(field: str, name: str) -> None:
    """附件名必须是**单个文件名**；带路径成分直接报错。

    为什么在 pdd 这层拦：素材下载器把附件名直接拼成压缩包路径
    （``doudian/publish/feishu/assets.py`` 的 ``archive_path = work / name``），
    名字里带 ``../`` 或绝对路径就能把文件写到素材目录之外，解压成功后还会对
    那个路径 ``unlink()``。抖店那边没有这层校验，pdd 入口先挡住。
    """
    text = str(name or "").strip()
    if not text:
        return
    lowered = text.replace("\\", "/")
    unsafe = (
        text in {".", ".."}
        or lowered.startswith("~")
        or any(ch in text for ch in ("/", "\\", ":"))
    )
    if unsafe:
        raise PddFeishuError(
            "素材附件名不能带路径成分: %r（字段=%s）。"
            "请在飞书里把该附件重命名成单个文件名（如 素材.zip）后重试。"
            % (name, field)
        )


def _assert_safe_attachment_names(product: dict[str, Any]) -> None:
    """下载前统一校验，避免把带路径的附件名交给 ``work / name``。"""
    for field, name in _iter_zip_attachment_names(product):
        _check_attachment_name(field, name)


def prepare_images(
    product: dict[str, Any],
    *,
    work_dir: str | Path | None = None,
    bitable: BitableClient | None = None,
) -> Path:
    """下载并解压素材 zip，返回资料根目录（复用抖店 `prepare_product_assets`）。

    抖店实现会顺手回填 `主图首图_电脑_路径` 等键，所以调用后
    再走 `to_pdd_task_params(product)` 就能拿到本地图片路径。

    这里传入 ``_ResumableMedia``：飞书附件链路慢且会中断流，
    用断点续传把「一次失败」变成「继续传」。
    """
    from doudian.publish.feishu.assets import AssetError, prepare_product_assets

    # 先验附件名再下载：下载器是 `work / name` 直接拼路径，带 `../` 的名字会
    # 把 zip 写到素材目录之外（2026-12-07 修）。
    _assert_safe_attachment_names(product)

    # 素材下载复用抖店的 ``prepare_product_assets``，它解析 zip 附件的优先级是
    # 「选择素材 → 其他图片 → 素材附件」，而**第一优先**那条要查产品素材表，
    # 需要 ``DOUDIAN_FEISHU_APP_TOKEN``（多维表 app token）。
    # pdd 的 .env 里没有这个键（它属于抖店的配置），所以这里补读一次 doudian/.env；
    # 只在缺失时读，避免覆盖调用方已有设置。
    if not (os.getenv("DOUDIAN_FEISHU_APP_TOKEN") or "").strip():
        try:
            from common.envload import load_envs

            load_envs("doudian")
        except Exception as exc:  # noqa: BLE001 — 读不到就按缺配置报错，不掩盖
            get_logger("pdd.publish.feishu").warning(
                "加载 doudian/.env 失败（素材下载可能缺 app_token）: %s", exc
            )

    work = Path(work_dir) if work_dir is not None else _asset_work_dir(product)
    media = None
    aid = (os.getenv("FEISHU_APP_ID") or "").strip()
    secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
    if aid and secret:
        media = _ResumableMedia(
            FeishuMediaClient(app_id=aid, app_secret=secret),
            max_rounds=int((os.getenv("PDD_ASSET_RETRY_ROUNDS") or "").strip() or 8),
        )
    try:
        return prepare_product_assets(
            product, work_dir=work, bitable=bitable, media=media
        )
    except AssetError as exc:
        raise PddFeishuError(f"素材准备失败: {exc}") from exc


# ─────────────────────────────────────────────────────────── 取数入口


def load_record(
    record_id: str,
    *,
    app_token: str | None = None,
    table_id: str | None = None,
    loader: Any | None = None,
    retries: int = 2,
) -> dict[str, Any]:
    """读一条飞书商品记录（复用抖店 loader 的 `get_product_record`）。

    带重试：到 ``open.feishu.cn`` 的读超时属于网络抖动，不是业务错误，
    重试一次往往就过；连续失败才抛 ``PddFeishuError``。
    """
    loader = loader or build_loader(app_token=app_token, table_id=table_id)
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            return loader.get_product_record(record_id)
        except Exception as exc:  # FeishuLoadError / FeishuApiError / 网络超时
            last = exc
            if attempt + 1 < max(1, retries):
                time.sleep(2 * (attempt + 1))
    raise PddFeishuError(f"读取飞书记录 {record_id} 失败: {last}") from last


def _first_spec_leaf(node: Any) -> dict[str, Any]:
    """规格树里找第一个带「价格」的叶子。

    ``load_spec_map_for_template`` 返回的是按规格值嵌套的树：
    ``{模版名: {"参数名": [...], "【30片】马卡绿": {"价格": 8.9, "现货库存": 1000, ...}}}``。
    pdd 当前走单 SKU，取首个有价格的叶子即可。
    """
    if not isinstance(node, dict):
        return {}
    if node.get("价格") not in (None, ""):
        return {"价格": node.get("价格"), "现货库存": node.get("现货库存")}
    for value in node.values():
        hit = _first_spec_leaf(value)
        if hit:
            return hit
    return {}


def load_spec_leaf(loader: Any, product: dict[str, Any]) -> dict[str, Any]:
    """从规格模版表取价格叶子（商品表 76 个字段里没有价格列）。

    查不到就返回 ``{}``，不阻断主链路——价格缺失最终由 ``to_pdd_task_params``
    的判断暴露，错误信息比这里抛更准。
    """
    resolve = getattr(loader, "resolve_spec_template_name", None)
    load_map = getattr(loader, "load_spec_map_for_template", None)
    if not callable(resolve) or not callable(load_map):
        return {}
    try:
        name = str(resolve(product) or "").strip()
        if not name:
            return {}
        return _first_spec_leaf(load_map(name))
    except Exception as exc:  # noqa: BLE001 — 规格表异常交给价格校验去报
        get_logger("pdd.publish.feishu").warning(
            "步骤:规格表取价失败 error_type=%s", type(exc).__name__
        )
        return {}


def load_task_params(
    record_id: str | None = None,
    *,
    app_token: str | None = None,
    table_id: str | None = None,
    loader: Any | None = None,
    with_assets: bool = False,
    asset_dir: str | Path | None = None,
    filter: str | None = None,
    task: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """飞书记录 → ``(record_id, pdd task_params)``。

    **走抖店的原流程**（2026-12-05 调整）
    --------------------------------------
    抖店的准备节点（``apps/feishu/prepare_product.py`` 的 doudian 分支）已经能产出
    一份完整的 ``task_param``：素材附件 / 选择素材 / 规格模板_list / 上架属性 /
    链接长标题 / 完整类目 …。pdd 之前自己另写了一套取数（``shape_task_params_from_record``
    + ``load_spec_leaf`` + ``to_pdd_task_params``），同一份飞书数据解析两遍、
    字段口径还不一样。

    现在直接调抖店的 ``build_task_params_from_queue_task``——它就是准备阶段用的那套，
    产出和抖店**完全一致**的结构；再用 ``normalize_doudian_task`` 把字段名对齐
    （链接长标题→商品标题、完整类目→cat_id、素材附件→图片目录）。

    准备阶段因此只需跑一次，抖店和拼多多共用同一份产物。

    :param record_id: 飞书记录 id；也可从 ``task["record_id"]`` 取。
    :param filter: 飞书筛选公式（兼容旧签名），命中第一条记录。
    :param task: 队列任务引用（``channel`` / ``shop`` / ``link_no``），透传给抖店入口。
    :param with_assets: True 时顺带下载素材 zip 并解压，把本地图片目录写进
        ``图片目录``（pipeline 会用它当图源）。
    """
    from doudian.publish.feishu.load import build_task_params_from_queue_task

    from .taskparam import normalize_doudian_task

    loader = loader or build_loader(app_token=app_token, table_id=table_id)

    # 只给筛选公式时先查到具体记录（兼容旧调用方）。
    rid = str(record_id or (task or {}).get("record_id") or "").strip()
    if not rid and filter:
        hits = loader.client.list_records(
            loader.app_token, loader.product_table, filter=filter, page_size=1, max_pages=1
        )
        first = (hits or [{}])[0] if isinstance(hits, list) else {}
        rid = str(first.get("record_id") or "").strip()
        if not rid:
            raise PddFeishuError(f"飞书筛选未命中记录: {filter}")
    if not rid:
        raise PddFeishuError("缺少飞书 record_id")

    # 抖店入口要的是一份「队列任务引用」，把已知字段拼进去。
    source: dict[str, Any] = dict(task or {})
    source["record_id"] = rid
    try:
        product = build_task_params_from_queue_task(source, loader=loader)
    except Exception as exc:  # FeishuLoadError / 模版缺失
        raise PddFeishuError(f"抖店准备流程取数失败({rid}): {exc}") from exc

    if with_assets:
        prepare_images(product, work_dir=asset_dir)

    # 字段归一化：抖店产物 → pdd 上架字段（标题/类目/素材/价格兜底）。
    normalized = normalize_doudian_task(
        product,
        # 类目在线查需要 client；这里没有就直接用 task_param 里已有的 cat_id
        client=None,
        asset_dir=asset_dir,
        with_assets=False,  # 素材上面已经处理过，避免重复下载
    )
    normalized.setdefault("记录id", rid)
    return str(normalized["记录id"]), normalized


# ─────────────────────────────────────────────────────────── 结果回写


def write_publish_result(
    record_id: str,
    report: dict[str, Any],
    *,
    app_token: str | None = None,
    table_id: str | None = None,
    client: BitableClient | None = None,
    loader: Any | None = None,
) -> dict[str, Any]:
    """把上架结果回写飞书（复用抖店 `update_publish_status`）。

    回写是附加动作：失败只返回 warning，不改上架结论。
    """
    if report.get("dry_run") or (report.get("skipped") and not report.get("reconciled")):
        return {"ok": True, "skipped": True}
    from ._lease import _check_lease

    loader = loader or build_loader(app_token=app_token, table_id=table_id, client=client)
    # 预检可能申请过空草稿。此时写商品 ID 会让重跑误入「核验已发商品」分支。
    validation_error = report.get("validation_error")
    goods_id = None if validation_error else report.get("goods_id")
    verification = report.get("verify") or {}
    state = str(verification.get("state") or "")
    # 飞书「上架状态」这个单选只有「已上架」和「数据异常」两个值，中间态一律
    # 写进备注。所以这里要先定「算不算上架成功」。
    #
    # **``submitted`` 也算成功**（2026-12-08 杰哥指出 + 修）：
    #
    # 旧条件要求 ``state == "online"`` 严格相等，把 ``submitted`` 排除在外。
    # 而 ``submitted`` 在 ``pdd.goods.verify_published`` 里的含义是：
    # 「商品页是前端壳、抓不到线上内容，但**后台已有素材**（latest_material 非空）」
    # ——这正是「平台已受理、发布流程走完」的正常终态。
    #
    # 排除它的后果就是这次现场：整单 ``submitted=True``、``job ok=True``、
    # 商品在后台正常，飞书却被写成「数据异常」，上架时间/商品链接也没写。
    # 用「严格等 online」当唯一成功判据，在商品页改版/壳页时就必然误判。
    confirmed_online = (
        (report.get("submitted") or report.get("reconciled"))
        and not report.get("submission_uncertain")
        and state in ("online", "submitted")
        and verification.get("ok") is True
    )
    status = "已上架" if confirmed_online else "数据异常"
    state_note = {
        "pending": "平台审核中，未确认在售",
        "offline": "平台显示不在售",
        "unknown": "已提交但查询结果不明",
        "submitted": "后台已有素材，商品页为前端壳未直接确认在售",
    }.get(state, "")
    if report.get("submission_uncertain"):
        state_note = "提交回执不明，请查原商品，勿直接重发"
    elif report.get("reconciled") and not confirmed_online and not state_note:
        state_note = "原商品未确认在售，未重新提交"
    elif not report.get("submitted") and not report.get("reconciled") and report.get("ok"):
        state_note = "仅保存草稿，未正式提交"

    detail = (
        f"goods_id={goods_id} "
        f"submit={'是' if report.get('submitted') else '否'} "
        f"verify={state or '-'}"
    )
    if state_note:
        detail = f"{detail} {state_note}"
    if report.get("error"):
        detail = f"{detail} 错误={report['error']}"

    link = f"https://mobile.yangkeduo.com/goods.html?goods_id={goods_id}" if goods_id else None
    last_warning = ""
    for _ in range(3):
        _check_lease()
        try:
            loader.update_publish_status(
                record_id,
                status=status,
                product_id=str(goods_id) if goods_id else None,
                product_link=link,
                # 缺图和未知属性可能有多项，直接写完整清单，避免被通用状态前缀挤掉。
                remark=validation_error or detail[:190],
                publish_time_ms=int(time.time() * 1000) if status == "已上架" else None,
            )
            return {"ok": True, "status": status, "fields": ["上架状态", "商品ID", "商品链接", "备注"]}
        except Exception as exc:  # FeishuLoadError / FeishuApiError
            last_warning = str(exc)
    return {"ok": False, "warning": f"回写失败（不影响上架）: {last_warning}"}
