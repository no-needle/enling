# -*- coding: utf-8 -*-
"""飞书素材下载与解压（对照 process70 素材段）。

流程
----
1. 优先「选择素材」关联 → 素材表「产品素材」zip
2. 若关联缺失/无效：回退商品表「其他图片」附件 zip（兼容无选择素材的单）
3. 再不行：回退「素材附件」字段 zip
4. ``FeishuMediaClient.download_file`` 落盘 → 解压 → 找资料根
5. 若缺 ``01.jpg``，从「主图首图-电脑/手机」附件补下

rar：本仓一期不强制依赖 rarfile；遇到 .rar 抛明确错误，提示先转 zip。
"""

from __future__ import annotations

# os：读 DOUDIAN_ASSET_DIR / 飞书素材表 app_token。
import os

# shutil：清空工作目录。
import shutil

# zipfile：解压 zip。
import zipfile

# urllib.parse.quote：把附件 extra(JSON) 拼进 download URL。
from urllib.parse import quote

# Path：素材路径。
from pathlib import Path

# typing：商品 dict。
from typing import Any

from common.feishu import BitableClient, FeishuApiError, FeishuMediaClient
from common.runlog import get_logger

from .load import build_bitable_client
from .product import DEFAULT_FOLDERS


class AssetError(Exception):
    """素材下载/解压失败。"""


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or "").strip()


def find_asset_root(base: Path, marker: str = "电脑端主图-其他素材") -> Path:
    """在 base 下递归找含 marker 子目录的父路径。"""
    base = Path(base)
    if (base / marker).is_dir():
        return base
    for root, dirs, _files in os.walk(base):
        if marker in dirs:
            return Path(root)
    raise AssetError(f"未找到含 {marker!r} 的素材目录，搜索根={base}")


def clear_dir(path: Path) -> None:
    """清空目录内容（保留目录本身）。"""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    for child in path.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink(missing_ok=True)


def _fix_zip_name(info: zipfile.ZipInfo) -> str:
    """把 zip 条目名还原成正确的中文。

    为什么需要这一步
    ----------------
    zip 格式有两种文件名编码约定：

    1. 通用标志位 bit 11（``0x800``）置位 → 文件名是 **UTF-8**；
    2. 未置位 → 官方规定是 **CP437**（DOS 时代的 OEM 代码页）。

    而 Windows 上用资源管理器 / WinRAR / 好压打的包，绝大多数**不打 bit 11**，
    文件名实际写成 **GBK**。Python 的 ``zipfile`` 严格按规范用 CP437 解码，
    于是「会阴冲洗器」变成 ``╗ß╥⌡│σ╧┤╞≈``（2026-12-05 真机踩到：同一个商品
    解出两个目录，5 张电脑端主图全落在乱码目录里，上架后轮播图只剩 1 张）。

    所以：没打 UTF-8 标记的条目，先按 CP437 **反向编码**回原始字节，
    再用 GBK 解码。GBK 解不出来（真正的 CP437 英文名 / 其它编码）就原样返回。
    """
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for enc in ("gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return name


def _safe_target(dest: Path, name: str) -> Path:
    """拼出解压目标路径，并挡掉 zip slip（``../`` 穿越）。"""
    target = (dest / name).resolve()
    root = dest.resolve()
    if root != target and root not in target.parents:
        raise AssetError(f"zip 条目越界: {name}")
    return target


def unzip_archive(archive: Path, dest: Path) -> Path:
    """解压 zip 到 dest；返回解压根（单顶层目录则返回该目录）。

    **不用 ``zf.extractall``**：它按 CP437 解文件名，Windows 打的包会把中文
    目录名解成乱码（见 :func:`_fix_zip_name`）。这里逐条解压并修正编码。
    """
    archive = Path(archive)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    suffix = archive.suffix.lower()
    if suffix == ".rar":
        raise AssetError(
            f"暂不支持 rar：{archive}。请改为 zip，或本机安装 unrar 后扩展"
        )
    if suffix not in (".zip",):
        # 有些附件无后缀，尝试当 zip
        if not zipfile.is_zipfile(archive):
            raise AssetError(f"不是 zip 文件: {archive}")
    with zipfile.ZipFile(archive, "r") as zf:
        for info in zf.infolist():
            name = _fix_zip_name(info)
            # 目录条目：建好就走
            if name.endswith("/") or name.endswith("\\"):
                _safe_target(dest, name).mkdir(parents=True, exist_ok=True)
                continue
            target = _safe_target(dest, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    children = [p for p in dest.iterdir() if p.name != archive.name]
    dirs = [p for p in children if p.is_dir()]
    if len(dirs) == 1 and len(children) == 1:
        return dirs[0]
    return dest


def resolve_existing_asset_root(product: dict[str, Any]) -> Path | None:
    """若商品里已有本地素材路径且有效，直接返回资料根；否则 None。"""
    raw = product.get("资料文件夹地址") or product.get("asset_dir")
    if raw:
        p = Path(str(raw))
        if p.is_dir():
            try:
                return find_asset_root(p, DEFAULT_FOLDERS["pc"])
            except AssetError:
                if (p / DEFAULT_FOLDERS["pc"]).is_dir():
                    return p
    for key in ("主图首图_电脑_路径", "详情首图_路径", "主图首图_手机_路径"):
        pic = product.get(key)
        if not pic:
            continue
        fp = Path(str(pic))
        if fp.is_file():
            # …/电脑端主图-其他素材/01.jpg → 资料根
            return fp.parent.parent
    return None


def _attachment_item(field: Any) -> dict[str, Any] | None:
    """取飞书附件字段第一项（含 file_token / url / name）。"""
    if isinstance(field, list) and field:
        item = field[0]
        return item if isinstance(item, dict) else None
    if isinstance(field, dict):
        return field
    return None


def _attachment_token(att: dict[str, Any]) -> str:
    """附件 token：file_token / token / attachmentToken / id。"""
    return str(
        att.get("file_token")
        or att.get("token")
        or att.get("attachmentToken")
        or att.get("id")
        or ""
    ).strip()


def _attachment_extra_url(att: dict[str, Any]) -> str | None:
    """优先用附件自带 url；否则用 extra 拼 download 查询串（多维表权限）。"""
    url = str(att.get("url") or "").strip()
    if url:
        return url
    extra = str(att.get("extra") or "").strip()
    token = _attachment_token(att)
    if extra and token:
        # 开放平台 medias 下载可带 extra（bitablePerm）
        return (
            "https://open.feishu.cn/open-apis/drive/v1/medias/"
            f"{token}/download?extra={quote(extra, safe='')}"
        )
    return None


def _is_zip_attachment(att: dict[str, Any]) -> bool:
    """判断附件是否像 zip 压缩包（其他图片字段可能混有散图）。"""
    name = str(att.get("name") or "").lower()
    mime = str(att.get("mimeType") or att.get("type") or "").lower()
    if name.endswith(".zip") or name.endswith(".rar"):
        return True
    if "zip" in mime or "compressed" in mime or "rar" in mime:
        return True
    return False


def pick_zip_attachment(field: Any) -> dict[str, Any] | None:
    """从附件字段列表中优先挑 zip；没有则退回第一项 dict。"""
    items: list[Any]
    if isinstance(field, list):
        items = field
    elif isinstance(field, dict):
        items = [field]
    else:
        return None
    dicts = [x for x in items if isinstance(x, dict)]
    if not dicts:
        return None
    for att in dicts:
        if _is_zip_attachment(att) and _attachment_token(att):
            return att
    # 无明确 zip 标记时：仍试第一项（有的附件无后缀）
    first = dicts[0]
    return first if _attachment_token(first) else None


def _download_attachment_as(
    media: FeishuMediaClient,
    field: Any,
    dest: Path,
) -> Path | None:
    """把附件字段第一项下载到 dest；成功返回 Path，缺 token 返回 None。

    对齐影刀：上架商品表「主图首图-电脑/手机」「详情页首图」是独立附件，
    不一定打进「选择素材」zip；zip 里常见只有 02.jpg 起的其他主图。
    """
    att = _attachment_item(field)
    if not att:
        return None
    file_token = _attachment_token(att)
    if not file_token:
        return None
    extra_url = _attachment_extra_url(att)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    return media.download_file(file_token, dest, extra_url=extra_url)


def _fill_first_pic_paths(
    product: dict[str, Any],
    root: Path,
    *,
    media: FeishuMediaClient | None = None,
) -> None:
    """解压后按约定子目录填首图路径；缺文件时分别从飞书三字段补下。

    约定
    ----
    - ``主图首图-电脑`` → ``{根}/电脑端主图-其他素材/01.jpg`` → ``主图首图_电脑_路径``
    - ``主图首图-手机`` → ``{根}/手机端主图-其他素材/01.jpg`` → ``主图首图_手机_路径``
    - ``详情页首图`` → ``{根}/详情页切片-其他素材/00_详情首图.jpg`` → ``详情首图_路径``
      （若无详情页首图附件，路径回退电脑首图）
    """
    pc_dir = root / DEFAULT_FOLDERS["pc"]
    phone_dir = root / DEFAULT_FOLDERS["phone"]
    detail_dir = root / DEFAULT_FOLDERS["detail"]
    pc_first = pc_dir / "01.jpg"
    phone_first = phone_dir / "01.jpg"
    detail_first = detail_dir / "00_详情首图.jpg"

    def _has_stem(folder: Path, stem: str) -> bool:
        # zip 里常见 01.jpeg；只认 01.jpg 会再补一张首图，手机目录变成 6 张超限。
        return any(
            (folder / f"{stem}{ext}").is_file()
            for ext in (".jpg", ".jpeg", ".png", ".webp")
        )

    def _existing_stem(folder: Path, stem: str) -> Path | None:
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            path = folder / f"{stem}{ext}"
            if path.is_file():
                return path
        return None

    # zip 往往不含首图；有 media 时按字段分别落盘
    if media is not None:
        if not _has_stem(pc_dir, "01"):
            try:
                _download_attachment_as(
                    media, product.get("主图首图-电脑"), pc_first
                )
            except FeishuApiError as exc:
                raise AssetError(f"下载主图首图-电脑失败: {exc}") from exc
        if not _has_stem(phone_dir, "01"):
            try:
                _download_attachment_as(
                    media, product.get("主图首图-手机"), phone_first
                )
            except FeishuApiError as exc:
                raise AssetError(f"下载主图首图-手机失败: {exc}") from exc
        if not detail_first.is_file() and _attachment_item(
            product.get("详情页首图")
        ):
            try:
                _download_attachment_as(
                    media, product.get("详情页首图"), detail_first
                )
            except FeishuApiError as exc:
                raise AssetError(f"下载详情页首图失败: {exc}") from exc

    product["资料文件夹地址"] = str(root)
    pc_path = _existing_stem(pc_dir, "01")
    phone_path = _existing_stem(phone_dir, "01")
    product["主图首图_电脑_路径"] = str(pc_path) if pc_path else ""
    product["主图首图_手机_路径"] = str(phone_path) if phone_path else ""
    if detail_first.is_file():
        product["详情首图_路径"] = str(detail_first)
    else:
        # 无独立详情首图时回退电脑首图
        product["详情首图_路径"] = product["主图首图_电脑_路径"]


def _resolve_select_material_zip(
    product: dict[str, Any],
    *,
    material_app_token: str | None,
    bitable: BitableClient | None,
) -> dict[str, Any] | None:
    """从「选择素材」关联读素材表「产品素材」；无效则返回 None（交给回退）。"""
    select = product.get("选择素材") or []
    if not isinstance(select, list) or not select:
        return None
    first = select[0]
    if not isinstance(first, dict):
        return None
    table_id = str(first.get("table_id") or "").strip()
    record_ids = first.get("record_ids") or []
    if not table_id or not record_ids:
        return None
    material_rid = str(record_ids[0]).strip()
    if not material_rid:
        return None

    app_token = (
        material_app_token
        or _env("DOUDIAN_FEISHU_MATERIAL_APP_TOKEN")
        or _env("DOUDIAN_FEISHU_APP_TOKEN")
    ).strip()
    if not app_token:
        raise AssetError("缺少素材表 app_token（DOUDIAN_FEISHU_APP_TOKEN）")

    client = bitable or build_bitable_client()
    try:
        data = client.get_record(app_token, table_id, material_rid)
    except FeishuApiError as exc:
        raise AssetError(f"读素材记录失败: {exc}") from exc
    record = data.get("record") if isinstance(data, dict) else data
    if not isinstance(record, dict):
        raise AssetError("素材记录为空")
    fields = record.get("fields") or {}
    files = fields.get("产品素材") or []
    att = pick_zip_attachment(files)
    if not att:
        raise AssetError("素材记录无「产品素材」附件")
    return att


def resolve_material_zip_attachment(
    product: dict[str, Any],
    *,
    material_app_token: str | None = None,
    bitable: BitableClient | None = None,
) -> tuple[dict[str, Any], str]:
    """解析待下载的素材 zip 附件。

    :return: ``(附件 dict, 来源说明)``
    优先级：选择素材.产品素材 → 其他图片 → 素材附件
    """
    att = _resolve_select_material_zip(
        product,
        material_app_token=material_app_token,
        bitable=bitable,
    )
    if att is not None:
        return att, "选择素材"

    for key in ("其他图片", "素材附件"):
        picked = pick_zip_attachment(product.get(key))
        if picked is not None:
            return picked, key

    raise AssetError(
        "无法下载素材：选择素材缺少 table_id/record_ids，"
        "且「其他图片」「素材附件」也无可用 zip 附件"
    )


def prepare_product_assets(
    product: dict[str, Any],
    *,
    work_dir: str | Path | None = None,
    material_app_token: str | None = None,
    bitable: BitableClient | None = None,
    media: FeishuMediaClient | None = None,
    prefer_local: bool = False,
) -> Path:
    """下载并解压素材 zip，返回资料根目录。

    优先「选择素材」关联；无效时回退「其他图片」/「素材附件」压缩包。
    解压后才推导 ``资料文件夹地址`` / ``主图首图_*_路径``。

    ``prefer_local=True`` 仅调试用：已有本地解压目录时可跳过下载。
    """
    # 首图附件补下也需要 media；prefer_local 时同样可能缺 01.jpg
    if media is None:
        aid = _env("FEISHU_APP_ID")
        sec = _env("FEISHU_APP_SECRET")
        if not aid or not sec:
            raise AssetError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET")
        media = FeishuMediaClient(app_id=aid, app_secret=sec)

    if prefer_local:
        existing = resolve_existing_asset_root(product)
        if existing is not None:
            _fill_first_pic_paths(product, existing, media=media)
            return existing

    work = Path(
        work_dir
        or _env("DOUDIAN_ASSET_DIR")
        or (Path.home() / "Desktop" / "上架文件夹")
    )
    clear_dir(work)

    att, source = resolve_material_zip_attachment(
        product,
        material_app_token=material_app_token,
        bitable=bitable,
    )
    file_token = _attachment_token(att)
    if not file_token:
        raise AssetError(f"素材附件缺少 token（来源={source}）")
    extra_url = _attachment_extra_url(att)
    name = str(att.get("name") or "material.zip")

    get_logger("doudian.publish.assets").info(
        "步骤:下载素材zip source=%s name=%s",
        source,
        name,
    )

    archive_path = work / name
    try:
        media.download_file(file_token, archive_path, extra_url=extra_url)
    except FeishuApiError as exc:
        raise AssetError(f"下载素材失败({source}): {exc}") from exc

    extracted = unzip_archive(archive_path, work)
    try:
        archive_path.unlink(missing_ok=True)
    except OSError:
        pass

    root = find_asset_root(extracted, DEFAULT_FOLDERS["pc"])
    # 第二步：zip 解压后，用商品表「主图首图-*」附件补 01.jpg（影刀同款）
    _fill_first_pic_paths(product, root, media=media)
    return root
