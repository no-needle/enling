"""抖音类目属性模板命令行入口。

典型用法：
- ``python -m douyin_leimu -c "服装 > 女装 > 连衣裙"``
- ``python -m douyin_leimu -f categories.txt``
- ``python -m douyin_leimu --all``（全量遍历，自动复用已抓取缓存）
- ``python -m douyin_leimu --all --catalog-only``（仅导出中文类目清单）

标准库用途：
- ``argparse``：解析命令行参数并生成帮助；
- ``json``：支持 JSON 类目清单与读取目录缓存；
- ``os``：读取配置环境变量；
- ``pathlib``：定位默认输出目录和会话文件；
- ``sys``：控制标准输出、错误输出与进程退出码。
"""

from __future__ import annotations

# argparse：定义 CLI 参数。
import argparse

# json：读取 JSON 输入清单和全量目录缓存。
import json

# os：读取本应用环境变量。
import os

# Path：定位默认输出目录及输入文件。
from pathlib import Path

# sys：返回退出码，错误写 stderr。
import sys

from common.envload import load_envs
from common.runlog import get_logger
from doudian.client import DoudianClient

from .browser import SchemaBrowser, default_session_path
from .category import CategoryError, crawl_all_categories
from .feishu_sync import run_feishu_sync
from .pdd_sync import PDD_TARGET_BASE_TOKEN, run_pdd_sync
from .service import TemplateCrawler, _atomic_write_json, _now_text


DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "output"


def _default_output_dir() -> Path:
    raw = (os.getenv("DOUYIN_LEIMU_OUTPUT_DIR") or "").strip()
    return Path(raw) if raw else DEFAULT_OUTPUT_DIR


def _add_input_file(specs: list[str | list[str]], path: Path) -> None:
    """读取文本或 JSON 类目清单。

    文本：一行一个类目，忽略空行和 ``#`` 注释行；
    JSON：数组或 ``{categories: [...]}``，元素可为路径字符串、levels 数组或含
    ``category``/``path``/``levels`` 的对象。这种格式可明确表达名称里含斜杠的类目。
    """
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        items = data.get("categories") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise CategoryError("JSON 输入需为数组或包含 categories 数组")
        for item in items:
            if isinstance(item, str):
                specs.append(item)
            elif isinstance(item, list):
                specs.append([str(level) for level in item])
            elif isinstance(item, dict):
                levels = item.get("levels")
                category = item.get("category") or item.get("path")
                if isinstance(levels, list):
                    specs.append([str(level) for level in levels])
                elif isinstance(category, str):
                    specs.append(category)
                else:
                    raise CategoryError(f"JSON 类目项缺少 category/path/levels：{item!r}")
            else:
                raise CategoryError(f"不支持的 JSON 类目项：{item!r}")
        return

    for line in text.splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        specs.append(item)


def _collect_specs(args: argparse.Namespace) -> list[str | list[str]]:
    specs: list[str | list[str]] = []
    for category in args.category or []:
        specs.append(category)
    for raw_path in args.file or []:
        path = Path(raw_path)
        if not path.is_file():
            raise CategoryError(f"类目文件不存在：{path}")
        _add_input_file(specs, path)
    return specs


def _write_catalog(path: Path, categories: list[dict], errors: list[dict]) -> None:
    _atomic_write_json(
        path,
        {
            "generated_at": _now_text(),
            "count": len(categories),
            "errors": errors,
            "categories": categories,
        },
    )


def _load_or_crawl_catalog(
    client: DoudianClient,
    output_dir: Path,
    *,
    refresh_catalog: bool,
    interval: float,
) -> tuple[list[dict], list[dict]]:
    """加载已有类目目录，或按可用类目树重新遍历并落盘。"""
    catalog_path = output_dir / "data" / "category_catalog.json"
    if catalog_path.is_file() and not refresh_catalog:
        try:
            cached = json.loads(catalog_path.read_text(encoding="utf-8"))
            categories = cached.get("categories") if isinstance(cached, dict) else None
            if isinstance(categories, list) and categories:
                errors = cached.get("errors") if isinstance(cached.get("errors"), list) else []
                print(f"复用类目目录：{len(categories)} 个叶子（{catalog_path}）")
                return categories, errors
        except (OSError, ValueError):
            pass
    print("开始遍历抖店中文类目树，请等待……")
    categories, errors = crawl_all_categories(client, delay_seconds=interval)
    _write_catalog(catalog_path, categories, errors)
    print(f"类目目录已保存：{len(categories)} 个叶子，{len(errors)} 个错误（{catalog_path}）")
    return categories, errors


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m douyin_leimu",
        description="抖音类目中文路径 → 抖店类目属性模板（Excel + 原始 JSON）",
    )
    parser.add_argument(
        "-c", "--category", action="append", default=[], metavar="PATH",
        help="类目中文路径，可重复。例：'服装 > 女装 > 连衣裙' 或 '女装 > 连衣裙'；短名有歧义时写全路径。",
    )
    parser.add_argument(
        "-f", "--file", action="append", default=[], metavar="FILE",
        help="类目清单文件，可重复；支持 UTF-8 TXT（一行一个）或 JSON 数组。",
    )
    parser.add_argument("--all", action="store_true", help="遍历全部可用叶子类目并获取属性模板，支持缓存续跑")
    parser.add_argument("--catalog-only", action="store_true", help="只遍历并导出全部中文类目目录，不请求属性")
    parser.add_argument("--refresh-catalog", action="store_true", help="忽略已有类目目录，重新遍历类目树")
    parser.add_argument("--refresh", action="store_true", help="忽略已有属性缓存，重新调用 getSchema 并生成模板")
    parser.add_argument(
        "--feishu-sync", action="store_true",
        help="读取飞书源表：抖音且属性模版表为空的类目 → 抓取属性 → 目标空间建表 → 回填链接",
    )
    parser.add_argument(
        "--feishu-limit", type=int, default=None, metavar="N",
        help="仅处理源表中前 N 条待处理抖音类目，便于分批实测；省略时处理全部",
    )
    parser.add_argument(
        "--pdd-sync", action="store_true",
        help="拼多多同步：读取源表拼多多且属性模版表为空的类目 → 抓属性 → 拼多多模板空间建表 → 回填链接",
    )
    parser.add_argument(
        "--pdd-limit", type=int, default=None, metavar="N",
        help="仅处理源表中前 N 条待处理拼多多类目，便于分批实测",
    )
    parser.add_argument(
        "--pdd-crawl-only", action="store_true",
        help="拼多多只抓取属性并生成本地 JSON/Excel，不写目标表、不回填链接",
    )
    parser.add_argument("--pdd-account", default=None, help="拼多多账号别名；默认 PDD_ACCOUNT 或账号仓库 default")
    parser.add_argument("--pdd-session", default=None, help="拼多多 Session JSON；显式指定时优先于账号别名")
    parser.add_argument(
        "--pdd-cdp", default=None,
        help="拼多多独立 Chrome CDP；默认 PDD_CHROME_CDP 或 http://127.0.0.1:9223",
    )
    parser.add_argument("--pdd-goods-id", type=int, default=None, help="拼多多模板接口上下文商品ID（可选）")
    parser.add_argument("--pdd-commit-id", default=None, help="拼多多模板接口上下文提交单ID（可选）")
    parser.add_argument("-o", "--output-dir", default=None, help="输出目录；默认 douyin_leimu/output 或 DOUYIN_LEIMU_OUTPUT_DIR")
    parser.add_argument("--session", default=None, help="抖店 Cookie 会话 JSON；默认复用 doudian/.doudian_session.json")
    parser.add_argument("--shop", default=None, help="目标店铺名；省略时沿用 DOUDIAN_PUBLISH_SHOP 或当前登录店铺")
    parser.add_argument("--title", default="属性模板采集", help="getSchema 请求使用的商品标题上下文")
    parser.add_argument(
        "--image-url", action="append", default=[], metavar="URL",
        help="可选主图 URL，可重复；用于需要商品图片上下文的类目属性返回，不执行上传或提交。",
    )
    parser.add_argument("--interval", type=float, default=1.0, help="连续调用接口的间隔秒数，默认 1.0")
    return parser


def main(argv: list[str] | None = None) -> int:
    load_envs("doudian", "douyin_leimu")
    parser = _build_parser()
    args = parser.parse_args(argv)
    output_dir = Path(args.output_dir) if args.output_dir else _default_output_dir()
    output_dir = output_dir.resolve()
    session_path = Path(args.session) if args.session else default_session_path()
    all_mode = bool(args.all or args.catalog_only)
    if args.pdd_sync:
        if args.feishu_sync or all_mode or args.category or args.file:
            print("--pdd-sync 单独使用；源表类目由飞书筛选，不再叠加 --feishu-sync/--category/--file/--all。", file=sys.stderr)
            return 2
        if args.pdd_limit is not None and args.pdd_limit <= 0:
            print("--pdd-limit 需为正整数。", file=sys.stderr)
            return 2
        cdp_url = (args.pdd_cdp or os.getenv("PDD_CHROME_CDP") or "http://127.0.0.1:9223").strip()
        try:
            report = run_pdd_sync(
                output_dir=output_dir,
                account=args.pdd_account,
                session_path=args.pdd_session,
                cdp_url=cdp_url,
                refresh=args.refresh,
                limit=args.pdd_limit,
                goods_id=args.pdd_goods_id,
                goods_commit_id=args.pdd_commit_id,
                crawl_only=bool(args.pdd_crawl_only),
            )
        except KeyboardInterrupt:
            print("已中断。已完成的类目模板和飞书表保留，下次会复用缓存并继续。", file=sys.stderr)
            return 130
        except Exception as exc:  # noqa: BLE001 — CLI 统一出口
            get_logger("douyin_leimu").error("步骤:拼多多同步失败 error=%s", f"{type(exc).__name__}: {exc}")
            print(f"拼多多同步失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        summary = report.get("summary") or {}
        if args.pdd_crawl_only:
            print(
                f"拼多多属性抓取完成：成功 {summary.get('fetched', 0)} 个类目，"
                f"失败 {summary.get('failed', 0)}；未写目标表、未回填链接。"
            )
        else:
            print(
                f"拼多多同步完成：成功 {summary.get('success', 0)} 个类目，"
                f"失败 {summary.get('failed', 0)}，新建表 {summary.get('tables_created', 0)}，"
                f"复用表 {summary.get('tables_reused', 0)}，回填链接 {summary.get('links_updated', 0)} 条。"
            )
        print(f"本次选中 {report.get('selected', 0)} 条源记录；运行前待处理总数 {report.get('total_missing', 0)}。")
        print(f"拼多多模板空间：https://waibabymother.feishu.cn/base/{PDD_TARGET_BASE_TOKEN}")
        print(f"运行报告：{output_dir / 'reports' / 'pdd_feishu_sync_report.json'}")
        print(f"源记录快照：{output_dir / 'data' / 'pdd_source_snapshot.json'}")
        if args.pdd_crawl_only:
            failed_rows = [row for row in report.get("categories") or [] if row.get("状态") == "失败"]
        else:
            failed_rows = [row for row in report.get("categories") or [] if row.get("状态") != "成功"]
        for row in failed_rows[:10]:
            print(f"失败：{' > '.join(row.get('输入类目') or [])}｜{row.get('错误') or '-'}", file=sys.stderr)
        return 1 if failed_rows else 0

    if args.feishu_sync:
        if all_mode or args.category or args.file:
            print("--feishu-sync 单独使用；源表类目由飞书筛选，不再叠加 --category/--file/--all。", file=sys.stderr)
            return 2
        if args.feishu_limit is not None and args.feishu_limit <= 0:
            print("--feishu-limit 需为正整数。", file=sys.stderr)
            return 2
        if args.interval < 0:
            print("--interval 需为不小于 0 的数值。", file=sys.stderr)
            return 2
        try:
            report = run_feishu_sync(
                output_dir=output_dir,
                title=args.title,
                pic_urls=args.image_url,
                refresh=args.refresh,
                request_interval=args.interval,
                limit=args.feishu_limit,
                session_path=session_path,
                shop=args.shop,
            )
        except KeyboardInterrupt:
            print("已中断。已创建的表与已回填链接保留，下一次同步会复用已建表并继续补齐。", file=sys.stderr)
            return 130
        except Exception as exc:  # noqa: BLE001 — CLI 统一出口，输出不含凭据
            get_logger("douyin_leimu").error("步骤:飞书同步失败 error=%s", f"{type(exc).__name__}: {exc}")
            print(f"飞书同步失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        summary = report.get("summary") or {}
        print(
            f"飞书同步完成：成功 {summary.get('success', 0)} 个类目，"
            f"失败 {summary.get('failed', 0)}，新建表 {summary.get('tables_created', 0)}，"
            f"复用表 {summary.get('tables_reused', 0)}，回填链接 {summary.get('links_updated', 0)} 条。"
        )
        print(f"本次选中 {report.get('selected', 0)} 条源记录；运行前待处理总数 {report.get('total_missing', 0)}。")
        print(f"运行报告：{output_dir / 'reports' / 'feishu_sync_report.json'}")
        print(f"源记录快照：{output_dir / 'data' / 'feishu_source_snapshot.json'}")
        failed_rows = [row for row in report.get("categories") or [] if row.get("状态") != "成功"]
        for row in failed_rows[:10]:
            print(f"失败：{' > '.join(row.get('输入类目') or [])}｜{row.get('错误') or '-'}", file=sys.stderr)
        return 1 if failed_rows else 0

    try:
        specs = _collect_specs(args)
    except (CategoryError, OSError, ValueError) as exc:
        print(f"类目清单读取失败：{exc}", file=sys.stderr)
        return 2
    if not all_mode and not specs:
        parser.print_usage(sys.stderr)
        print("请传 --category、--file 或 --all；先用 --help 查看示例。", file=sys.stderr)
        return 2
    if args.catalog_only and specs:
        print("--catalog-only 只导出全部类目目录；与 --category/--file 同用时请改为 --all。", file=sys.stderr)
        return 2
    if args.interval < 0:
        print("--interval 需为不小于 0 的数值。", file=sys.stderr)
        return 2

    logger = get_logger("douyin_leimu")
    logger.info("步骤:启动类目属性应用 output=%s all=%s catalog_only=%s", output_dir, all_mode, args.catalog_only)

    if args.catalog_only:
        # 该模式不读取属性；已有会话有效时无需启动浏览器。会话文件过期或接口无返回时，
        # 自动回退 SchemaBrowser 复用现有登录/切店流程并重新同步 Cookie。
        categories: list[dict] = []
        errors: list[dict] = []
        need_browser = False
        try:
            client = DoudianClient()
            client.load_session(session_path)
        except (OSError, ValueError):
            need_browser = True
        if not need_browser:
            try:
                categories, errors = _load_or_crawl_catalog(
                    client,
                    output_dir,
                    refresh_catalog=args.refresh_catalog,
                    interval=max(args.interval, 0.0),
                )
            except Exception as exc:  # noqa: BLE001 — 会话过期时转入浏览器刷新
                logger.warning("步骤:目录接口首次查询失败 error=%s", f"{type(exc).__name__}: {exc}")
            if not categories:
                need_browser = True
                print("已有会话未返回类目，尝试同步浏览器登录态后重新查询。", file=sys.stderr)
        if need_browser:
            try:
                with SchemaBrowser(session_path=session_path, shop=args.shop) as env:
                    client = env.client
                    assert client is not None
                    categories, errors = _load_or_crawl_catalog(
                        client,
                        output_dir,
                        refresh_catalog=args.refresh_catalog,
                        interval=max(args.interval, 0.0),
                    )
            except Exception as exc:  # noqa: BLE001 — CLI 汇总错误，不输出完整 Cookie
                print(f"类目目录导出失败：{type(exc).__name__}: {exc}", file=sys.stderr)
                return 1
        print(f"类目目录：{output_dir / 'data' / 'category_catalog.json'}")
        if not categories:
            print("类目目录为空，请检查登录态和类目接口返回。", file=sys.stderr)
            return 1
        print(f"完成：{len(categories)} 个叶子，{len(errors)} 个遍历错误。")
        return 1 if errors else 0

    catalog_had_errors = False
    try:
        with SchemaBrowser(session_path=session_path, shop=args.shop) as env:
            client = env.client
            assert client is not None
            if all_mode:
                categories, catalog_errors = _load_or_crawl_catalog(
                    client,
                    output_dir,
                    refresh_catalog=args.refresh_catalog,
                    interval=max(args.interval, 0.0),
                )
                catalog_had_errors = bool(catalog_errors)
                if catalog_errors:
                    print(
                        f"类目目录有 {len(catalog_errors)} 个遍历错误，详见 category_catalog.json；其余类目继续抓取。",
                        file=sys.stderr,
                    )
                if not categories:
                    print("类目目录为空，请检查登录态和类目接口返回。", file=sys.stderr)
                    return 1
                crawler = TemplateCrawler(
                    client,
                    env.fetch_schema,
                    output_dir=output_dir,
                    title=args.title,
                    pic_urls=args.image_url,
                    refresh=args.refresh,
                    request_interval=args.interval,
                )
                report = crawler.run_categories(categories)
            else:
                report = TemplateCrawler(
                    client,
                    env.fetch_schema,
                    output_dir=output_dir,
                    title=args.title,
                    pic_urls=args.image_url,
                    refresh=args.refresh,
                    request_interval=args.interval,
                ).run_specs(specs)
    except KeyboardInterrupt:
        print("已中断。已完成的类目已落盘，再次运行可自动续跑。", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 — 登录/浏览器初始化失败统一出口
        logger.error("步骤:应用失败 error=%s", f"{type(exc).__name__}: {exc}")
        print(f"运行失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    ok = [row for row in report if row.get("状态") in {"成功", "复用缓存"}]
    failed = [row for row in report if row.get("状态") == "失败"]
    print(f"完成：成功/缓存复用 {len(ok)} 个，失败 {len(failed)} 个。")
    print(f"汇总表：{output_dir / '属性模板汇总.xlsx'}")
    print(f"单类目模板：{output_dir / 'templates'}")
    print(f"原始 Schema：{output_dir / 'data' / 'schemas'}")
    if failed:
        for row in failed[:10]:
            print(f"失败：{row.get('输入类目') or '-'}｜{row.get('错误') or '-'}", file=sys.stderr)
        if len(failed) > 10:
            print(f"其余 {len(failed) - 10} 条失败见汇总表“失败记录”。", file=sys.stderr)
        return 1
    if catalog_had_errors:
        print("属性抓取已完成，但全量类目目录存在遍历错误；可稍后用 --refresh-catalog 重试补齐。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
