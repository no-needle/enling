# -*- coding: utf-8 -*-
"""飞书素材下载与解压（对照 process70 素材段）。

流程
----
1. 优先「选择素材」关联 → 素材表「产品素材」zip
2. 若关联缺失/无效：回退商品表「其他图片」附件 zip（兼容无选择素材的单）
3. 再不行：回退「素材附件」字段 zip
4. ``FeishuMediaClient.download_file`` 落盘 → 解压 → 找资料根
   5. 电脑和手机首图取素材目录排序第一张（数字感知，``2.jpg`` 在 ``10.jpg`` 前）

多产品共存约定（2026-12 加固）
----------------------------
上架工作目录（默认桌面 ``上架文件夹``）里可能同时躺着多个产品的素材包，
结构完全一样、只差目录名。因此：

- **每个产品独占子目录** ``work/<产品名或zip名>/``，``clear_dir`` 只清自己那份，
  绝不整目录清空（早期实现会删掉别的产品的包）；
- ``find_asset_root`` 遇到多个同结构候选时，按 ``asset_name_hints(product)``
  （销售产品 / 选择素材 / 链接编号 / zip 名）选中本产品；选不唯一就报错，
  **不允许**「取第一个」——素材串包比报错更难查。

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

# re：拆出文件名里的数字，按数值确定素材首图顺序。
import re

# typing：商品 dict。
from typing import Any

from domains.product.settings import product_settings
from taskhub_feishu import BitableClient, FeishuApiError, FeishuMediaClient
from taskhub_core.runlog import get_logger

from .load import build_bitable_client
from .images import (
    DEFAULT_FOLDERS,
    list_images,
    normalize_asset_name,
)


class AssetError(Exception):
    """素材下载/解压失败。"""


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or "").strip()


def _first_text(value: Any) -> str:
    """飞书字段 → 第一个文本值（兼容 str / list[dict{text}]）。"""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("text", "name", "value"):
            if value.get(key):
                return str(value[key]).strip()
        return ""
    if isinstance(value, list):
        for item in value:
            text = _first_text(item)
            if text:
                return text
    return ""


def asset_name_hints(
    product: dict[str, Any], archive_name: str = ""
) -> list[str]:
    """收集「可能是素材包目录名」的线索，用于多产品共存时定位本次的包。

    来源优先级：``销售产品`` > ``选择素材`` 文本 > ``链接编号`` > zip 名。
    用途见 :func:`find_asset_root`：同一个上架文件夹里放多个产品的同结构
    素材包时，必须靠这些名字才能选对，否则会静默串包（拿别人的图去上架）。
    """
    hints: list[str] = []
    for key in ("销售产品", "选择素材", "链接编号", "商品名称"):
        text = _first_text(product.get(key))
        if text:
            hints.append(text)
    if archive_name:
        hints.append(Path(str(archive_name)).stem)
    # 去重（按规范化形式判重），保持出现顺序
    out: list[str] = []
    seen: set[str] = set()
    for hint in hints:
        norm = normalize_asset_name(hint)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(hint)
    return out


def _root_matches(root: Path, base: Path, normalized_names: list[str]) -> bool:
    """候选素材根是否命中某个产品名（比较相对路径的每一段目录名）。"""
    try:
        parts = root.resolve().relative_to(base.resolve()).parts
    except ValueError:
        parts = (root.name,)
    for part in parts:
        norm_part = normalize_asset_name(part)
        for name in normalized_names:
            if not norm_part or not name:
                continue
            if norm_part == name or (len(name) >= 2 and name in norm_part):
                return True
    return False


def find_asset_root(
    base: Path,
    marker: str = DEFAULT_FOLDERS["pc"],
    *,
    names: list[str] | tuple[str, ...] | None = None,
) -> Path:
    """在 base 下找含 ``marker`` 子目录的素材根。

    多个候选时**必须**靠 ``names`` 决定（``asset_name_hints`` 产出）：

    - 命中唯一 → 返回它；
    - 命中多个 / 一个都没命中 → 抛 :class:`AssetError` 并列出候选。

    为什么不沿用「取 os.walk 第一个」
    ------------------------------
    实测：目录里同时放「本色刀纸」「会阴冲洗器」两个同结构素材包时，
    ``os.walk`` 的顺序会让本产品拿到**另一个产品**的素材根，且不报错——
    上架出去就是串图串规格。素材错投比报错更难排查，所以宁可停下来。
    """
    base = Path(base)
    candidates: list[Path] = []
    if (base / marker).is_dir():
        candidates.append(base)
    else:
        for root, dirs, _files in os.walk(base):
            if marker in dirs:
                candidates.append(Path(root))
    uniq: dict[Path, Path] = {}
    for candidate in candidates:
        uniq[candidate.resolve()] = candidate
    # 排序只为「同目录树多次调用顺序稳定」，不代表优先级。
    found = sorted(uniq.values(), key=lambda p: str(p).casefold())
    if not found:
        raise AssetError(f"未找到含 {marker!r} 的素材目录，搜索根={base}")
    if len(found) == 1:
        return found[0]

    normalized = [normalize_asset_name(text) for text in (names or []) if str(text).strip()]
    normalized = [text for text in normalized if text]
    shown = [str(path) for path in found]
    if normalized:
        matched = [path for path in found if _root_matches(path, base, normalized)]
        if len(matched) == 1:
            return matched[0]
        if len(matched) > 1:
            raise AssetError(
                f"素材根不唯一：候选 {shown} 都与产品名 {list(names or [])} 相符，"
                "请一次只放一个产品的素材，或清理重复目录"
            )
    raise AssetError(
        f"素材根不唯一：{base} 下有 {len(found)} 个同结构素材包 {shown}，"
        f"但产品名 {list(names or [])} 一个都没匹配上。"
        "请确认目录名含产品名，或一次只保留一个产品的素材"
    )


def _safe_dir_name(text: str, fallback: str = "assets") -> str:
    """把产品名/zip 名变成安全的 Windows 目录名。"""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(text or ""))
    cleaned = cleaned.strip().strip(".").strip()
    if not cleaned:
        return fallback
    return cleaned[:60]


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
    """若商品里已有本地素材路径且有效，直接返回资料根；否则 None。

    多产品共存时用 ``asset_name_hints`` 选中本产品那一份；选不唯一就当作
    「没有可复用素材」返回 None（交给正常下载流程，避免用错包）。
    """
    raw = product.get("资料文件夹地址") or product.get("asset_dir")
    if raw:
        p = Path(str(raw))
        if p.is_dir():
            try:
                return find_asset_root(
                    p, DEFAULT_FOLDERS["pc"], names=asset_name_hints(product)
                )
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


def _fill_first_pic_paths(
    product: dict[str, Any],
    root: Path,
) -> None:
    """从素材目录选主图，详情首图复用电脑主图的第一张。

    ``list_images`` 已按数字感知排序（``2.jpg`` 在 ``10.jpg`` 前），
    所以「第一张」直接取列表首项即可，不需要再单独排一次。
    """
    pc_dir = root / DEFAULT_FOLDERS["pc"]
    phone_dir = root / DEFAULT_FOLDERS["phone"]

    pc_list = list_images(pc_dir)
    phone_list = list_images(phone_dir)
    pc_path = pc_list[0] if pc_list else None
    phone_path = phone_list[0] if phone_list else None
    product["主图首图_电脑_路径"] = str(pc_path) if pc_path else ""
    product["主图首图_手机_路径"] = str(phone_path) if phone_path else ""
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

    settings = {} if material_app_token else product_settings()
    app_token = (material_app_token or settings["MATERIAL_APP_TOKEN"] or settings["APP_TOKEN"]).strip()
    if not app_token:
        raise AssetError("缺少素材表 app_token（PRODUCT_FEISHU_APP_TOKEN）")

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
    if media is None:
        aid = _env("FEISHU_APP_ID")
        sec = _env("FEISHU_APP_SECRET")
        if not aid or not sec:
            raise AssetError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET")
        media = FeishuMediaClient(app_id=aid, app_secret=sec)

    if prefer_local:
        existing = resolve_existing_asset_root(product)
        if existing is not None:
            _fill_first_pic_paths(product, existing)
            return existing

    work = Path(
        work_dir
        or _env("DOUDIAN_ASSET_DIR")
        or (Path.home() / "Desktop" / "上架文件夹")
    )
    work.mkdir(parents=True, exist_ok=True)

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

    # 每个产品独占一个子目录，**只清自己的**：
    # 早期实现是 ``clear_dir(work)`` 清空整个上架文件夹——只要目录里还放着
    # 另一个产品的同结构素材包（或两台 worker 共用 DOUDIAN_ASSET_DIR），
    # 就会被整块删掉，而且删的是「上次跑过的别人的素材」。
    hints = asset_name_hints(product, name)
    run_dir = work / _safe_dir_name(hints[0] if hints else Path(name).stem)
    clear_dir(run_dir)

    get_logger("doudian.publish.assets").info(
        "步骤:下载素材zip source=%s name=%s dir=%s",
        source,
        name,
        run_dir,
    )

    archive_path = run_dir / name
    try:
        media.download_file(file_token, archive_path, extra_url=extra_url)
    except FeishuApiError as exc:
        raise AssetError(f"下载素材失败({source}): {exc}") from exc

    extracted = unzip_archive(archive_path, run_dir)
    try:
        archive_path.unlink(missing_ok=True)
    except OSError:
        pass

    # run_dir 内只会有一个产品的包；多候选时仍按产品名收口。
    root = find_asset_root(extracted, DEFAULT_FOLDERS["pc"], names=hints)
    # 第二步：解压后按素材目录选首图
    _fill_first_pic_paths(product, root)
    return root
