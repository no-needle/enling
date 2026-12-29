"""属性模板抓取编排层：解析类目、校验响应、缓存与批量导出。

设计取舍：
- 网络抓取与 Excel 生成分离，抓取函数由调用方注入，便于单测不启动浏览器；
- 每个成功类目立即保存原始 JSON 与单类目工作簿，批量中断后可按叶子 ID 复用；
- 单类目失败只进入汇总，不阻断其它类目；全量查询耗时较长时可反复运行自动续跑。

标准库用途：
- ``datetime``：生成本地时区抓取时间与文件名时间戳；
- ``json``：保存原始 schema、检查点报告和目录清单；
- ``os``：原子替换 JSON/工作簿文件；
- ``pathlib``：管理输出目录和文件路径；
- ``re``：清理 Windows 文件名中的非法字符；
- ``time``：控制每次 schema 请求的间隔。
"""

from __future__ import annotations

# datetime：记录抓取时间（带本机时区）。
from datetime import datetime

# json：读写响应缓存、报告和清单。
import json

# os：原子替换已写好的临时文件。
import os

# Path：统一输出路径，避免依赖当前工作目录。
from pathlib import Path

# re：清理类目名中 Windows 不允许用于文件名的字符。
import re

# time：请求节流和测试注入。
import time

# typing：说明注入的抓取函数及返回结构。
from typing import Any, Callable

from taskhub_core.runlog import get_logger

from .category import resolve_category
from .excel import (
    build_category_workbook,
    build_summary_workbook,
    save_workbook_atomic,
)
from .schema import parse_property_definitions, validate_schema_body


FetchSchema = Callable[..., dict[str, Any]]


def _now_text() -> str:
    """使用本地时区生成 Excel 可直接阅读的时间文本。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _atomic_write_json(path: Path, payload: Any) -> None:
    """JSON 先写临时文件再替换，避免进程结束时留下半截文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def safe_filename(value: str, *, fallback: str = "category", limit: int = 90) -> str:
    """把标准中文路径转换成稳定的 Windows 安全文件名。"""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value)
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip(" ._")
    if not cleaned:
        cleaned = fallback
    return cleaned[:limit].rstrip(" ._") or fallback


class TemplateCrawler:
    """单个抖店客户端上的属性模板抓取器。

    ``fetch_schema`` 通常为 ``SchemaBrowser.fetch_schema``；测试可注入返回固定
    响应的普通函数。方法参数为 ``(leaf_id, title=..., pic_urls=...)``。
    """

    def __init__(
        self,
        client: Any,
        fetch_schema: FetchSchema,
        *,
        output_dir: str | Path,
        title: str = "属性模板采集",
        pic_urls: list[str] | None = None,
        refresh: bool = False,
        request_interval: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.fetch_schema = fetch_schema
        self.output_dir = Path(output_dir).resolve()
        self.title = title
        self.pic_urls = list(pic_urls or [])
        self.refresh = refresh
        self.request_interval = max(0.0, float(request_interval))
        self.sleep_fn = sleep_fn
        self.logger = get_logger("doudian.leimu")
        self.schema_dir = self.output_dir / "data" / "schemas"
        self.template_dir = self.output_dir / "templates"
        self.report_dir = self.output_dir / "reports"
        for directory in (self.output_dir, self.schema_dir, self.template_dir, self.report_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self._first_fetch = True

    def _request_context(self) -> dict[str, Any]:
        return {"title": self.title, "pic_urls": self.pic_urls}

    def _schema_path(self, leaf_id: Any) -> Path:
        return self.schema_dir / f"{leaf_id}.json"

    def _template_path(self, category: dict[str, Any], leaf_id: Any) -> Path:
        name = safe_filename(
            str(category.get("full_path") or category.get("input_text") or category.get("category_id") or ""),
            limit=80,
        )
        return self.template_dir / f"{name}__{leaf_id}.xlsx"

    def _load_cached(
        self,
        category: dict[str, Any],
    ) -> tuple[dict[str, Any], str] | None:
        """读取叶子 ID 缓存；类目不符、格式损坏或缺少模板时转为重新抓取。"""
        leaf_id = category.get("category_leaf_id") or category.get("category_id")
        schema_path = self._schema_path(leaf_id)
        template_path = self._template_path(category, leaf_id)
        if not schema_path.is_file() or not template_path.is_file():
            return None
        try:
            # 新 Schema 已写成功但工作簿保存失败时会留下“Schema 比模板新”的状态。
            # 此时不能把旧工作簿当缓存复用，应重新抓取/保存以恢复一致。
            if template_path.stat().st_mtime_ns < schema_path.stat().st_mtime_ns:
                return None
            body = json.loads(schema_path.read_text(encoding="utf-8"))
            validate_schema_body(body, leaf_id)
            fetched_at = datetime.fromtimestamp(schema_path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
            return body, fetched_at
        except Exception as exc:
            # SchemaError 等异常都在此转为重新抓取；保存失败仍交给外层统一记录。
            self.logger.warning("步骤:缓存不可复用 leaf=%s error=%s", leaf_id, type(exc).__name__)
            return None

    def _write_success(
        self,
        category: dict[str, Any],
        body: dict[str, Any],
        fetched_at: str,
        status: str,
        *,
        persist: bool = True,
    ) -> dict[str, Any]:
        """保存某个类目的原始响应和模板，并返回汇总所需字段。

        ``persist=False`` 用于缓存复用：只读取已有原始 JSON，不重写 Schema/工作簿，
        从而支持只读目录，也避免文件被 Excel 等程序打开时因 Windows 锁导致失败。
        需要按新解析逻辑重建旧模板时使用 ``--refresh``。
        """
        leaf_id = category.get("category_leaf_id") or category.get("category_id")
        validate_schema_body(body, leaf_id)
        schema_path = self._schema_path(leaf_id)
        template_path = self._template_path(category, leaf_id)
        if persist:
            _atomic_write_json(schema_path, body)
            workbook = build_category_workbook(
                category,
                body,
                fetched_at=fetched_at,
                request_context=self._request_context(),
                raw_schema_path=str(schema_path),
            )
            save_workbook_atomic(workbook, template_path)
        property_rows, _ = parse_property_definitions(body)
        required_count = sum(1 for row in property_rows if row.get("是否必填") == "是")
        self.logger.info(
            "步骤:属性模板就绪 leaf=%s attributes=%s required=%s status=%s",
            leaf_id,
            len(property_rows),
            required_count,
            status,
        )
        return {
            "序号": 0,
            "输入类目": category.get("input_text") or "",
            "标准路径": category.get("full_path") or "",
            "叶子类目ID": str(leaf_id),
            "状态": status,
            "属性数": len(property_rows),
            "必填属性数": required_count,
            "属性模板文件": str(template_path),
            "原始Schema文件": str(schema_path),
            "抓取时间": fetched_at,
            "错误": "",
            "_category": category,
            "_body": body,
            "_properties": property_rows,
        }

    def process_category(self, category: dict[str, Any]) -> dict[str, Any]:
        """处理已经解析好的类目；异常转成失败行，供批量继续执行。"""
        leaf_id = category.get("category_leaf_id") or category.get("category_id")
        try:
            cached = None if self.refresh else self._load_cached(category)
            if cached is not None:
                body, fetched_at = cached
                result = self._write_success(category, body, fetched_at, "复用缓存", persist=False)
            else:
                # 首个请求无需等待；后续请求按配置节流，降低浏览器连续签名压力。
                if not self._first_fetch and self.request_interval > 0:
                    self.sleep_fn(self.request_interval)
                self._first_fetch = False
                self.logger.info(
                    "步骤:获取属性 schema leaf=%s path=%s",
                    leaf_id,
                    category.get("full_path") or category.get("input_text") or "",
                )
                body = self.fetch_schema(
                    leaf_id,
                    title=self.title,
                    pic_urls=list(self.pic_urls),
                )
                validate_schema_body(body, leaf_id)
                fetched_at = _now_text()
                result = self._write_success(category, body, fetched_at, "成功")
            result["_property_rows"] = [
                {
                    "标准路径": result["标准路径"],
                    "叶子类目ID": result["叶子类目ID"],
                    **row,
                    "限制信息（平台原字段）": str(row.get("_limits") or ""),
                    "属性模板文件": result["属性模板文件"],
                }
                for row in result["_properties"]
            ]
            return result
        except Exception as exc:  # noqa: BLE001 — 单个类目失败继续处理批量中的下一项
            message = f"{type(exc).__name__}: {exc}"
            self.logger.error("步骤:属性模板失败 leaf=%s error=%s", leaf_id, message)
            return {
                "序号": 0,
                "输入类目": category.get("input_text") or "",
                "标准路径": category.get("full_path") or "",
                "叶子类目ID": str(leaf_id or ""),
                "状态": "失败",
                "属性数": 0,
                "必填属性数": 0,
                "属性模板文件": "",
                "原始Schema文件": "",
                "抓取时间": "",
                "错误": message,
                "_property_rows": [],
            }

    def run_specs(self, specs: list[str | list[str] | tuple[str, ...]]) -> list[dict[str, Any]]:
        """解析中文输入并逐项抓取，返回完整报告行；失败会写入失败记录页。"""
        report: list[dict[str, Any]] = []
        total = len(specs)
        for index, spec in enumerate(specs, start=1):
            label = " > ".join(str(x) for x in spec) if isinstance(spec, (list, tuple)) else str(spec)
            self.logger.info("步骤:处理类目进度=%s/%s input=%s", index, total, label)
            try:
                category = resolve_category(self.client, spec)
                report.append(self.process_category(category))
            except Exception as exc:  # noqa: BLE001 — 名称解析失败也保留为可重试记录
                message = f"{type(exc).__name__}: {exc}"
                self.logger.error("步骤:类目解析失败 input=%s error=%s", label, message)
                report.append(
                    {
                        "序号": index,
                        "输入类目": label,
                        "标准路径": "",
                        "叶子类目ID": "",
                        "状态": "失败",
                        "属性数": 0,
                        "必填属性数": 0,
                        "属性模板文件": "",
                        "原始Schema文件": "",
                        "抓取时间": "",
                        "错误": f"类目解析：{message}",
                        "_property_rows": [],
                    }
                )
        self._finalize_report(report)
        return report

    def run_categories(self, categories: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """直接处理已经解析好的目录列表（全量遍历模式使用）。"""
        report: list[dict[str, Any]] = []
        total = len(categories)
        for index, category in enumerate(categories, start=1):
            self.logger.info(
                "步骤:处理已解析类目进度=%s/%s leaf=%s",
                index,
                total,
                category.get("category_leaf_id") or category.get("category_id"),
            )
            report.append(self.process_category(category))
        self._finalize_report(report)
        return report

    def _finalize_report(self, report: list[dict[str, Any]]) -> None:
        """去除内部字段，写跨类目属性汇总与机器可读报告。"""
        category_rows: list[dict[str, Any]] = []
        property_rows: list[dict[str, Any]] = []
        for index, item in enumerate(report, start=1):
            category_rows.append(
                {
                    "序号": index,
                    "输入类目": item.get("输入类目") or "",
                    "标准路径": item.get("标准路径") or "",
                    "叶子类目ID": item.get("叶子类目ID") or "",
                    "状态": item.get("状态") or "",
                    "属性数": item.get("属性数") or 0,
                    "必填属性数": item.get("必填属性数") or 0,
                    "属性模板文件": item.get("属性模板文件") or "",
                    "原始Schema文件": item.get("原始Schema文件") or "",
                    "抓取时间": item.get("抓取时间") or "",
                    "错误": item.get("错误") or "",
                }
            )
            property_rows.extend(item.get("_property_rows") or [])
        now = _now_text()
        summary_path = self.output_dir / "属性模板汇总.xlsx"
        workbook = build_summary_workbook(category_rows, property_rows, generated_at=now)
        save_workbook_atomic(workbook, summary_path)
        report_path = self.report_dir / "last_run_report.json"
        clean_report = [
            {key: value for key, value in row.items() if not key.startswith("_")}
            for row in category_rows
        ]
        _atomic_write_json(report_path, {"generated_at": now, "summary_file": str(summary_path), "categories": clean_report})
