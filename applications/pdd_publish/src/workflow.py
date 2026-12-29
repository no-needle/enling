# -*- coding: utf-8 -*-
"""``pdd_publish`` 的完整自动化入口（auto_run）：一次调用跑完「取数 → 上架」。

为什么不直接调 ``pipeline.publish_from_task_params``
--------------------------------------------------
``pipeline`` 只负责「拿到 task_params 之后怎么上架」。而真机跑通一条商品，
前面还有一整套**准备动作**，每一步都有坑（2026-12-05 全部踩过）：

======================  ====================================================
准备动作                 踩过的坑 / 结论
======================  ====================================================
① 注入 anti-content      风控查询接口（类目下钻 / 规格名 / 规格值 / 属性模板
                         / 运费模板）**必须**带它。缺了会回 40002/54001，
                         而且 ``client._with_retry`` 原来只在「已有凭证」时
                         刷新，导致干等 135 秒也过不去。
② 类目 cat_ids           必须**四级** ``[catId1, catId2, catId3, 0]``。
                         本地 ``category_map.json`` 只存末级，直接拿去保存会
                         被当成类目信息不完整。要在线下钻补全。
③ 规格值 spec_id         ``spec/by/name`` 的 ``name`` 是**规格值**（"洗护瓶"），
                         不是规格组名（"款式"）；``result`` 就是 ``spec_id``。
                         拿不到就用 ``spec_id=0 + is_custom=1``，平台回
                         ``13000005 规格的规格类型信息不一致``。
④ 属性模板 propertys_tid 必须真实 ``fetch_template`` 拿到，带 0 去保存必失败。
⑤ 素材目录分流           按子目录名认：``电脑端主图-其他素材`` / ``详情页切片``
                         / ``规格图`` / ``白底图``；``手机端主图`` / ``透明图``
                         拼多多不收。
⑥ 详情图双写             同一批图既进 ``gallery[].type=2``，又逐层写
                         ``decorationDetail``（priority 0 起），顺序必须一致。
======================  ====================================================

本模块把这些步骤**按正确顺序串好**，调用方只需要给「商品数据 + 店铺」，
换商品 / 换类目 / 换店铺都能直接跑。

用法
----
由 SDK 读取包含 job 和 payload 的任务文件，应用入口负责构造 AutoRunOptions。

代码里::

    from applications.pdd_publish.src.workflow import AutoRunOptions, auto_run

    report = auto_run(AutoRunOptions(task_param=payload["task_param"],
                                     shop="哇爱婴童用品旗舰店"))
    if not report["ok"]:
        print(report["block"])

依赖
----
- ``pdd.login.ensure_login`` / ``pdd.session.store``：按店铺加载会话。
- ``pdd.anti_content.generate_anti_content``：生成 anti-content（pdd-anti-content）。
- ``pdd.category_online.resolve_online``：类目名 → 四级 cat_ids。
- ``pdd.publish.images.split_asset_images``：素材目录分流。
- ``applications.pdd_publish.src.feishu.prepare_images``：素材 zip 下载解压。
- ``applications.pdd_publish.src.pipeline.publish_from_task_params``：上架主体。
"""

from __future__ import annotations

# 直接执行模块会绕过版本选择和试跑检查，明确以非零退出码提示旧脚本迁移。
if __name__ == "__main__":
    raise SystemExit("请使用 python -m taskhub_sdk run 任务文件.json")

# dataclass：参数对象（几十个可选开关，用 dict 传容易写错键名）。
from dataclasses import dataclass, field

# json：报告与 --json 入参。
import json

from pathlib import Path  # 定位离线素材、会话及报告。

# time：报告时间戳与节流。
import time

# typing：入参类型。
from typing import Any

from pdd.anti_content import generate_anti_content
from pdd.category_online import clear_cache as clear_category_cache
from pdd.category_online import resolve_online
from pdd.client import PddClient
from pdd.session.prepare import _prepare_client, _resolve_account_alias
from pdd.publish.images import AssetImageError, split_asset_images
from applications.pdd_publish.src.pipeline import (
    PublishError, PublishOptions, _PreflightError, _check_feishu_template,
    _select_spec_images, publish_from_task_params,
)
from applications.pdd_publish.src.taskparam import normalize_doudian_task

__all__ = ["AutoRunOptions", "auto_run", "main"]

# 用仓库统一的 runlog（taskhub_core.runlog.get_logger）而不是裸 logging：
# 裸 logger 不会挂到 ``logs/<job>/*.log`` 的文件 handler 上，
# 真机排障时 auto_run 的每一步都看不到（2026-12-05 踩过）。
from taskhub_core.runlog import get_logger

logger = get_logger("pdd.auto_run")


@dataclass
class AutoRunOptions:
    """一次 auto_run 的入参。除 ``shop`` 外全部可选。"""

    # ── 商品数据（三选一）────────────────────────────────────────────
    # 上游准备节点产出的 task_param（抖店格式，含素材附件/规格模板_list/上架属性）
    task_param: dict[str, Any] | None = None
    # 只给飞书记录 id 也行：auto_run 会自己走抖店准备流程取数
    record_id: str | None = None
    # 给完整 payload（含 shop_info / record_id / task_param）时用这个
    payload: dict[str, Any] | None = None
    # 飞书表定位：不给就按 task_param 里的表名/环境变量（PDD_FEISHU_*）推
    app_token: str | None = None
    table_id: str | None = None
    # 飞书筛选公式（``CurrentValue.[上架状态] = "待上架"``），用于「捞一条待上架」
    feishu_filter: str | None = None

    # ── 店铺与账号 ─────────────────────────────────────────────────
    # shop：上架目标店铺（决定商品归哪家店）。
    shop: str | None = None
    # account：多账号 Session 别名（``pdd/.pdd_sessions/<别名>.json``）。
    # 拼多多有「店铺名」和「登录账号别名」不是一回事的场景（一个账号管多店），
    # 所以两者分开；不给 account 就用 shop 去反查别名。
    account: str | None = None
    cdp_url: str | None = None
    session_path: str | Path | None = None
    # auto_login：会话掉线时**自动刷新**。
    # ``ensure_login`` 的策略是「先探针、必要才登录」——已登录时只多一次只读请求，
    # 掉线了才开浏览器/走登录流程。关掉它就退化成「读文件即用」，
    # Cookie 一过期整单直接报「会话已过期」（2026-12-07 踩到）。
    auto_login: bool = True
    # 登录凭据（走账密登录时用）。
    # **注意：``login_account`` 是拼多多登录账号名（手机号/账号），
    # 不是 session 别名 ``pdd_哇爱旗舰店``**——两者完全不同，别混用。
    # 都不给就从环境变量 ``PDD_LOGIN_ACCOUNT`` / ``PDD_LOGIN_PASSWORD`` 取。
    login_account: str | None = None
    login_password: str | None = None
    # 登录用的手机号（走短信验证码时用），不给则取 PDD_LOGIN_PHONE。
    login_phone: str | None = None

    # ── 草稿复用 ───────────────────────────────────────────────────
    # 给了 goods_id + commit_id 就编辑已有草稿，不新建壳（避免后台堆空壳）
    goods_id: int | None = None
    goods_commit_id: str | None = None

    # ── 克隆路径 ───────────────────────────────────────────────────
    # 给源商品就先把它的提交单复制过来（规格/属性/详情图/短标题全部继承），
    # 再局部更新价格库存。某些类目自己造 spec_id 造不出来时这是唯一出路。
    clone_from: int | None = None
    clone_commit_id: str | None = None

    # ── 素材 ───────────────────────────────────────────────────────
    # 已经下载解压好的素材目录；不给就按 task_param 的「素材附件」现下
    asset_dir: str | Path | None = None
    # 素材下载后的落盘根目录（None = pdd/.tmp/assets/<record_id>）
    asset_root: str | Path | None = None

    # ── 类目 ───────────────────────────────────────────────────────
    # 显式给完整类目（A>B>C）；不给就按 task_param 的「完整类目」在线查
    catalog: str | None = None
    # 关掉在线查类目（只信本地映射 / task 里已有的 cat_id）
    offline_category: bool = False

    # ── 行为 ───────────────────────────────────────────────────────
    do_submit: bool = True
    # 线上校验（抓 `mobile.yangkeduo.com` 商品页判断是否在线）。
    # **默认关**：① 那个页面是前端渲染壳，HTML 里没有商品信息，任何 goods_id
    # 都长这样，判不出来（state 恒为 unknown）；② 上架流程只该碰商家后台
    # ``mms.pinduoduo.com``，不必为一次无效校验多开一个买家端页面。
    verify: bool = False
    # 只组装 body 落盘、不发 save/submit（用来核对字段）
    dry_run: bool = False
    report_path: str | Path | None = None
    # 图片上传间隔（秒，随机区间）；(0,0) 关掉
    upload_interval_sec: tuple[float, float] = (1.5, 3.0)

    # 报告里额外塞的东西（飞书回写、上游 task_id 之类）
    extra: dict[str, Any] = field(default_factory=dict)


def _with_anti(cli: PddClient, cdp_url: str | None, fn: Any) -> Any:
    """临时挂上 anti-content 执行 ``fn``，**无论成败都清掉**。

    anti-content 统一通过 ``pdd-anti-content`` 本地生成器（或
    ``PDD_ANTI_SERVICE_URL`` 指定的 HTTP 服务）生成；``cdp_url`` 仅为旧调用
    签名兼容保留。``apply_anti_content(None)`` 会同时清掉 ``x-visit-time`` /
    ``referer``，不留残余（请求头必须成对出现，只清密文同样会 48143）。
    """
    injected = False
    try:
        anti = generate_anti_content()
        cli.apply_anti_content(anti)
        injected = True
        logger.info("步骤:临时挂上 anti-content 长度=%d", len(anti.value))
    except Exception as exc:  # noqa: BLE001 — 采不到就让接口自己去撞频控重试
        logger.warning(
            "步骤:anti-content 生成失败 %s: %s", type(exc).__name__, exc
        )
    try:
        return fn()
    finally:
        if injected:
            cli.apply_anti_content(None)


def _prepare_assets(
    opts: AutoRunOptions,
    task: dict[str, Any],
    *,
    record_id: str | None,
) -> None:
    """把素材准备好，并把四类图位写进 ``task``（值可能是本地路径或 URL）。

    优先级：
    1. ``opts.asset_dir`` 已给 → 直接分流；
    2. ``task["图片目录"]`` 已有 → 直接分流；
    3. 有「素材附件」→ 下载解压再分流；
    4. 都没有 → 保持原样（可能 task 里已经写好了 URL）。
    """
    work: Path | None = None
    if opts.asset_dir:
        work = Path(opts.asset_dir)
    elif folder := str(task.get("图片目录") or task.get("资料文件夹地址") or task.get("asset_root") or "").strip():
        # 与正式流水线使用相同的目录别名，预览也能读到飞书解压后回填的路径。
        work = Path(folder)
    elif task.get("素材附件") or task.get("选择素材"):
        from applications.pdd_publish.src.feishu import prepare_images

        root = Path(opts.asset_root) if opts.asset_root else None
        if root is not None and record_id:
            root = root / record_id
        work = prepare_images(task, work_dir=root)
        logger.info("步骤:素材已下载解压 %s", work)

    if work is None or not work.is_dir():
        logger.info("步骤:没有本地素材目录，沿用 task 里已有的图片字段")
        return

    # 统一转绝对路径：下面写进 task 的是**完整路径**，而 pipeline 那边会把
    # 相对路径按 ``asset_dir`` 再拼一次，相对路径会拼成
    # ``asset/asset/电脑端主图/01.jpg`` 从而报「图片不存在」（2026-12-05 踩到）。
    work = work.expanduser().resolve()

    try:
        image_set = split_asset_images(work)
    except AssetImageError as exc:
        logger.warning("步骤:素材分流失败，退回全目录扫描 %s", exc)
        task["图片目录"] = str(work)
        # 散图兜底没有识别出规格图目录。预览不能拿任务里残留的旧清单补图。
        task["规格图"] = []
        return

    task["图片目录"] = str(work)
    task["主图"] = [str(p) for p in image_set.mains]
    # 详情首图复用电脑主图，后面接素材包的切片。
    cover = image_set.mains[:1]
    detail_paths = cover + [path for path in image_set.details if path not in cover]
    task["详情图"] = [str(path) for path in detail_paths]
    task["规格图"] = [str(p) for p in image_set.specs]
    if image_set.white is not None:
        task["白底图"] = str(image_set.white)
    # 详情图本地路径留着：写 decorationDetail 楼层要量真实宽高
    task["_详情图本地"] = list(task["详情图"])
    logger.info("步骤:素材分流 %s", image_set.summary())


def _resolve_category(
    opts: AutoRunOptions,
    task: dict[str, Any],
    cli: PddClient,
) -> None:
    """补全四级 ``cat_id`` / ``cat_ids`` / ``cats``。

    平台要求 ``cat_ids`` 是 ``[一级, 二级, 三级, 0]``；本地映射表只存末级，
    直接拿去保存会被判类目信息不完整。所以**优先在线下钻**，失败才退回
    本地映射（那样至少 cat_id 是对的）。
    """
    if task.get("cat_ids") and len(task.get("cat_ids") or []) >= 3 and task.get("cat_id"):
        logger.info("步骤:类目沿用 task 里已有的 cat_ids=%s", task.get("cat_ids"))
        return

    text = str(
        opts.catalog
        or task.get("完整类目")
        or task.get("渠道类目")
        or task.get("渠道类目-可选")
        or ""
    ).strip()

    if text and not opts.offline_category:
        clear_category_cache()

        def _lookup() -> dict[str, Any]:
            try:
                return resolve_online(cli, full_path=text) or {}
            except Exception as exc:  # noqa: BLE001 — 在线失败退本地映射
                logger.warning(
                    "步骤:类目在线解析失败（转本地映射）%s: %s", type(exc).__name__, exc
                )
                return {}

        # 类目下钻是风控查询，临时挂 anti-content；用完 _with_anti 会清掉，
        # 避免污染后面的图片上传（48143）。
        resolved = _with_anti(cli, opts.cdp_url, _lookup)
        if resolved.get("cat_id"):
            task["cat_id"] = int(resolved["cat_id"])
            task["cat_ids"] = list(resolved.get("cat_ids") or [resolved["cat_id"]])
            if resolved.get("cats"):
                task["cats"] = list(resolved["cats"])
            logger.info(
                "步骤:类目在线解析 %s -> cat_id=%s cat_ids=%s",
                text,
                task["cat_id"],
                task["cat_ids"],
            )
            return

    # 本地映射兜底：只有末级 cat_id，cat_ids 也补成 [末级]；保存时平台可能仍
    # 报类目不完整，所以打警告提示人工补 catalog。
    if text:
        from pdd.category import cat_ids_for

        ids = cat_ids_for(text)
        if ids:
            task.setdefault("cat_id", ids[-1])
            task.setdefault("cat_ids", list(ids))
            logger.warning(
                "步骤:类目只有本地映射 cat_id=%s（cat_ids=%s 可能不是四级，"
                "保存若报类目不完整请显式传 catalog）",
                task["cat_id"],
                task["cat_ids"],
            )
            return

    logger.warning("步骤:没解析出类目，保存很可能失败（缺 cat_id）")


def _dump_body(task: dict[str, Any], cli: PddClient, opts: AutoRunOptions) -> dict[str, Any]:
    """dry-run：只组装 body 不提交，方便逐字段核对。

    **不上传图片**：本地路径就地替换成占位 URL。dry-run 的目的只是看 body
    结构（字段数 / skus / gallery / decorationDetail），真上传既慢又占额度。
    代价是 body 里的图片地址是假的，不能拿去直接保存。
    """
    from pdd.publish.commit import build_body
    from applications.pdd_publish.src.pipeline import build_draft_from_task_params

    def as_url(value: str) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        if text.startswith(("http://", "https://")):
            return text
        # 本地路径 → 占位 URL（保留文件名，方便在 body 里认出是哪张图）
        return "https://img.pddpic.com/dry-run/%s" % Path(text).name

    for key in ("主图", "详情图", "规格图"):
        task[key] = [as_url(u) for u in (task.get(key) or [])]
    if task.get("白底图"):
        task["白底图"] = as_url(task["白底图"])

    draft = build_draft_from_task_params(
        task,
        goods_id=int(opts.goods_id or 0),
        goods_commit_id=str(opts.goods_commit_id or ""),
        client=cli,
    )
    return build_body(draft)


# ─────────────────────────────────────────────────── 主流程


def auto_run(opts: AutoRunOptions) -> dict[str, Any]:
    """跑完一条商品的上架，返回报告 dict（``ok`` / ``block`` / ``steps``）。

    流程与每步的坑见模块 docstring。失败时报告里一定有 ``block``，
    可以直接喂给 Worker 上报。
    """
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    report: dict[str, Any] = {
        "ok": False,
        "started_at": started,
        "dry_run": bool(opts.dry_run),
        "steps": [],
        "block": [],
    }

    def step(name: str, **detail: Any) -> None:
        entry = {"step": name, "at": time.strftime("%Y-%m-%d %H:%M:%S"), **detail}
        report["steps"].append(entry)
        logger.info("步骤:%s %s", name, json.dumps(detail, ensure_ascii=False)[:300])

    try:
        # ── ① 解析入参 ─────────────────────────────────────────────
        payload = dict(opts.payload or {})
        task = dict(opts.task_param or payload.get("task_param") or {})

        # 店铺：显式 opst.shop > payload.shop_info.name > payload.shop >
        # task 里的 shop / 销售店铺（``--task-params-file`` 是纯 task_param
        # 文件，店铺只在业务字段里，不给这层兜底就取不到）。
        shop = str(
            opts.shop
            or (payload.get("shop_info") or {}).get("name")
            or payload.get("shop")
            or task.get("shop")
            or task.get("销售店铺")
            or ""
        ).strip()
        if not shop:
            raise PublishError(
                "必须给店铺名（opts.shop / payload.shop_info.name / task['销售店铺']）"
            )

        record_id = str(opts.record_id or payload.get("record_id") or task.get("记录id") or task.get("record_id") or "").strip()

        # ── ② 取数（task_param 为空时走抖店准备流程）──────────────────
        if not task:
            if not (record_id or opts.feishu_filter):
                raise PublishError("task_param 与 record_id / feishu_filter 至少给一个")
            from applications.pdd_publish.src.feishu import load_task_params

            record_id, task = load_task_params(
                record_id or None,
                app_token=opts.app_token,
                table_id=opts.table_id,
                filter=opts.feishu_filter,
                with_assets=False,
            )
            step("load_task_params", record_id=record_id, fields=len(task))

        report["record_id"] = record_id
        state = str(task.get("上架状态") or "").strip()
        if payload.get("force_republish"):
            task["_force_republish"] = True
        goods_text = str(task.get("商品ID") or "").strip()
        has_goods = goods_text.isdigit() and int(goods_text) > 0
        if state == "已上架" and not payload.get("force_republish"):
            logger.info("步骤:已有商品记录，跳过再次提交 status=%s", state)
            report["skip_reason"] = f"商品状态为{state}，本次跳过提交"
            report["ok"] = True
            report["skipped"] = True
            report["block"] = []
            return report
        if state in {"待核验", "审核中", "已下架"} and not has_goods and not payload.get("force_republish"):
            logger.info("步骤:状态%s且没有商品ID，不重新提交", state)
            report["skip_reason"] = f"飞书状态为{state}，没有商品ID，未重新提交"
            report["error"] = report["skip_reason"]
            report["ok"] = False
            report["skipped"] = True
            report["reconciled"] = True
            report["block"] = [report["skip_reason"]]
            return report

        # ── ③ 抖店字段归一化（标题/类目/素材/价格兜底）────────────────
        task = normalize_doudian_task(task, client=None, with_assets=False)
        step("normalize", title=str(task.get("商品标题") or "")[:36])

        # 此处只完成客户端初始化，不代表上传接口已通过校验。
        cli = _prepare_client(opts, shop)
        step("client_ready", upload_verified=False)

        # ── ⑤ 素材：分流（或下载后分流）────────────────────────────
        _prepare_assets(opts, task, record_id=record_id or None)
        step(
            "assets",
            mains=len(task.get("主图") or []),
            details=len(task.get("详情图") or []),
            specs=len(task.get("规格图") or []),
            white=bool(task.get("白底图")),
        )

        # ── ⑥ 类目：补四级 cat_ids ─────────────────────────────────
        _resolve_category(opts, task, cli)
        step(
            "category",
            cat_id=task.get("cat_id"),
            cat_ids=task.get("cat_ids"),
        )

        # ── ⑦ 草稿复用 ─────────────────────────────────────────────
        if opts.goods_id and opts.goods_commit_id:
            task["goods_id"] = int(opts.goods_id)
            task["goods_commit_id"] = str(opts.goods_commit_id)
            step("draft", mode="edit", goods_id=opts.goods_id, commit=opts.goods_commit_id)
        else:
            step("draft", mode="create")

        # ── ⑧ dry-run：只出 body ──────────────────────────────────
        if opts.dry_run:
            # 预览不走正式流水线。复用相同的文件名和飞书校验，保留路径以便按名绑定占位图。
            # 没有编辑 ID 时不为预览创建空商品，实时类目校验留到正式运行。
            task["规格图"] = _select_spec_images(task)
            task["_规格图本地"] = list(task["规格图"])
            _check_feishu_template(task, app_token=opts.app_token, table_id=opts.table_id, record_id=record_id)
            body = _dump_body(task, cli, opts)
            out = Path(opts.report_path or "runtime/pdd/.tmp/dry-run-body.json")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
            step(
                "dry_run_body",
                path=str(out),
                fields=len(body),
                skus=len(body.get("skus") or []),
                gallery=len(body.get("gallery") or []),
                decoration=len(body.get("decorationDetail") or []),
            )
            report["ok"] = True
            report["dry_run"] = True
            report["body_path"] = str(out)
            return report

        # ── ⑨ 上架主体（内部处理规格/属性/运费/详情图楼层）────────────
        popts = PublishOptions(
            do_submit=opts.do_submit,
            verify=opts.verify,
            allow_pending=True,
            # **不传 asset_dir**：素材已在 _prepare_assets 分流成绝对路径写进
            # task 的四个图位，pipeline 若再拿 asset_dir 当基准去拼相对路径，
            # 就会变成 ``asset_dir/asset_dir/...`` 从而报「图片不存在」。
            asset_dir=None,
            upload_interval_sec=opts.upload_interval_sec,
            # 克隆路径：给了源商品就先复制提交单再局部更新
            clone_from=opts.clone_from,
            clone_commit_id=opts.clone_commit_id,
            report_path=Path(opts.report_path or "runtime/pdd/.tmp/publish-auto-%s.json"
                             % time.strftime("%Y%m%d-%H%M%S")),
        )
        result = publish_from_task_params(
            task,
            options=popts,
            client=cli,
            record_id=record_id or None,
            app_token=opts.app_token,
            table_id=opts.table_id,
        )
        report.update({k: v for k, v in result.items() if k != "steps"})
        report["steps"].extend(result.get("steps") or [])
        report["ok"] = bool(result.get("ok"))
        return report

    except Exception as exc:  # noqa: BLE001 — 报告必须带错误返回
        # 应用在这里收到失败报告后统一回写一次。备注只传面向运营的原因，
        # 不将为了查询类目而申请的空草稿 ID 写到飞书「商品ID」。
        if isinstance(exc, _PreflightError):
            report["validation_error"] = str(exc)
        err = f"{type(exc).__name__}: {exc}"
        code = getattr(exc, "code", None)
        report["error"] = err
        report["error_code"] = code
        report["block"] = [str(err)]
        step("error", error=err[:300], code=code)
        return report
    finally:
        report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
