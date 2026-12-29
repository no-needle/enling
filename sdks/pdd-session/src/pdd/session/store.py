"""拼多多多账号 Session 仓库：一台机器同时管两个（或更多）店铺的登录态。

本文件职责
----------
1. **多账号隔离**：每个店铺账号一份 Session 文件，落在 ``pdd/.pdd_sessions/<渠道>_<店铺名>.json``，
   再配一份索引 ``accounts.json`` 记录别名 → 店铺名 / 脱敏 token / Cookie 数量 /
   探活状态 / 最后更新时间。
2. **原子落盘**：写文件走「临时文件 → ``os.replace``」，避免进程被杀时留下半截 JSON。
3. **跨进程互斥**：同一账号可能被「业务进程」「Cookie 守护进程」同时写，
   用 ``O_CREAT|O_EXCL`` 锁文件串行化写入（Windows / Linux 同一套实现，不引第三方库）。
4. **Cookie 合并**：从浏览器 CDP 拉到的是「页面可见的那部分 Cookie」，
   而纯接口请求会额外拿到 ``Set-Cookie``。两者必须合并而不是互相覆盖，
   否则每次同步浏览器都会把接口新增的 Cookie 冲掉，反之亦然。

为什么要这一层（设计动机）
--------------------------
之前单账号版本只有 ``pdd/.pdd_session.json`` 一个固定文件，导出 Cookie 就整份覆盖。
一旦接第二个店铺，就出现三个具体问题：

1. **串号**：两个店铺的 ``PASS_ID`` 相互覆盖，日志里看不出当前用的是哪个店；
2. **掉登录**：浏览器 ``PASS_ID`` 会滚动刷新，纯接口侧不落盘就一直用旧值，
   第二天批量上架直接 43001（登录态失效）；
3. **并发写坏文件**：调度器多进程同时刷新同一账号时，直接 ``write_text`` 会截断。

所以把「账号」提升为一等概念：别名（alias）是唯一键，路径由别名派生，
所有读写都过 ``AccountStore``，业务代码只需要 ``PddClient(account="哇爱-旗舰店")``。

相关知识点速览
--------------
- **``os.replace`` 的原子性**：同盘内 rename 是原子操作，读方要么看到旧文件、
  要么看到新文件，不会读到写了一半的内容（POSIX 语义；Windows 亦保证替换不撕裂）。
- **锁文件 vs 文件锁**：``fcntl.flock`` 在 Windows 上没有对应实现，
  ``msvcrt.locking`` 语义又不同。跨平台最省事的是「独占创建锁文件」
  （``O_CREAT|O_EXCL``）：创建成功者持有锁，删文件即释放。缺点是异常退出会留残留锁，
  所以这里带超时，超时后按「陈旧锁」处理并强制夺取，宁可冒少量竞争也不锁死业务。
- **Cookie 指纹**：把 ``(name, value)`` 排序后取 SHA-1，用来判断「这组 Cookie 是否变过」。
  只在变化时才写盘，避免每个请求都做一次磁盘 IO。

标准库依赖
----------
"""

from __future__ import annotations

# hashlib：算 Cookie 指纹（判断是否需要落盘），不用于任何安全用途。
import hashlib

# json：Session 文件与账号索引的序列化格式（与单账号 Session 同构，保持兼容）。
import json

# os：原子替换 ``os.replace``、锁文件 ``os.open`` 的排他创建标志。
import os

# random：临时文件名后缀，避免同进程并发写撞名。
import random

# re：别名归一化时剔除 Windows 非法文件名字符。
import re

# time：锁等待超时计时（单调时钟，不受系统时间调整影响）。
import time

# contextmanager：把「加锁 → 执行 → 释放」包成 with 语句，异常也能释放。
from contextlib import contextmanager

# dataclass：账号元信息用不可变结构，便于直接塞进 JSON / 日志。
from dataclasses import asdict, dataclass, field

# datetime：索引里记录可读时间戳（本地时区，方便人看）。
from datetime import datetime

# Path：所有路径操作统一走 pathlib，避免 Windows 反斜杠转义问题。
from pathlib import Path

# typing：类型标注，方便同事看签名就知道结构。
from typing import Any, Iterable, Iterator

# 包目录：默认仓库根放在 ``pdd/.pdd_sessions/``（与 ``.pdd_session.json`` 同级）。
from taskhub_core.envload import platform_state_dir  # 会话和设备库跟随设备根目录，不能写入 SDK 安装位置。

_PACKAGE_DIR = platform_state_dir("pdd")

# 默认仓库目录。可用 ``PDD_SESSION_DIR`` 覆盖（例如放到同步盘里做备份）。
DEFAULT_SESSION_DIR = _PACKAGE_DIR / ".pdd_sessions"

# 索引文件名：记录所有账号的元信息与默认账号。
INDEX_FILE_NAME = "accounts.json"

# 索引结构版本：将来字段变更时用于兼容旧文件。
INDEX_VERSION = 1

# 账号状态三态：
#   active  —— 最近一次探针/请求成功；
#   expired —— 明确收到登录态失效信号（302 / HTML 登录页 / 业务码）；
#   unknown —— 刚导入还没验证过，或验证时网络异常（不做有罪推定）。
STATUS_ACTIVE = "active"
STATUS_EXPIRED = "expired"
STATUS_UNKNOWN = "unknown"

# Windows 文件名禁用字符 + 控制字符。中文、空格、波浪号都允许（杰哥的店铺名是中文）。
_UNSAFE_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# 别名里的**装饰分隔符**：中文店铺名中间常插 ``-`` ``－`` ``·`` 让人看着舒服
# （``哇爱-旗舰店``），但它们对识别店铺没有任何意义，而且会造成「同一个店两种写法
# 两个文件」的问题。命名时统一剔除，让 ``哇爱-旗舰店`` 和 ``哇爱旗舰店`` 指向
# 同一个文件（2026-12-07 杰哥定的规则：文件叫 ``pdd_哇爱旗舰店.json``）。
#
# **注意不要包含下划线 ``_``**：渠道前缀本身是 ``pdd_``，把下划线当装饰符会
# 把前缀也吃掉（``pdd_xxx`` → ``pddxxx``）。
_ALIAS_DECOR = re.compile(r'[-－—–·•\s]+')

# 渠道前缀：**2026-12-07 起所有 session 文件统一命名 `<渠道>_<店铺名>`**。
#
# 为什么加前缀
# ------------
# 之前只写店铺名（``哇爱-旗舰店.json``），一个目录里还好；但拼多多、抖店、天猫、
# 快手如果将来共用一个账号目录，或者同一个人在不同渠道开了同名店铺，
# 「只看店铺名」就分不清是哪家的凭证。加上渠道前缀后：
#
#     哇爱-旗舰店.json            →  pdd_哇爱旗舰店.json
#     哇爱婴童用品旗舰店.json      →  pdd_哇爱婴童用品旗舰店.json
#
# ``AccountStore`` 是 pdd 包私有的，所以这里前缀写死 ``pdd``；抖店/天猫各有
# 自己的 session 模块，将来要统一时把各自的前缀传进来即可。
CHANNEL_PREFIX = "pdd"

# 别名最大长度：前缀占 4 个字符，留 44 给店铺名——够写「哇爱拼多多旗舰店A」，
# 又不至于撞 Windows 260 字符路径上限。
_MAX_ALIAS_LEN = 48

__all__ = [
    "DEFAULT_SESSION_DIR",
    "INDEX_FILE_NAME",
    "STATUS_ACTIVE",
    "STATUS_EXPIRED",
    "STATUS_UNKNOWN",
    "CHANNEL_PREFIX",
    "AccountMeta",
    "AccountStore",
    "cookie_fingerprint",
    "legacy_alias",
    "merge_cookies",
    "normalize_alias",
    "mask_token",
    "resolve_store_dir",
    "write_json_atomic",
]


# ────────────────────────────────────────────────────────────── 小工具


def resolve_store_dir(default: Path = DEFAULT_SESSION_DIR) -> Path:
    """仓库根目录：``PDD_SESSION_DIR`` 优先，否则包内 ``.pdd_sessions``。

    注意返回的是 ``Path`` 不保证已存在——第一次写入时才 ``mkdir``，
    这样只想跑单测/看帮助的场景不会在磁盘上留空目录。
    """
    raw = (os.getenv("PDD_SESSION_DIR") or "").strip()
    return Path(raw) if raw else default


def normalize_alias(raw: str) -> str:
    """把用户给的账号别名规整成安全文件名，并补上渠道前缀。

    **命名规则（2026-12-07 起）**：``<渠道>_<店铺名>``，例如 ``pdd_哇爱旗舰店``。

    处理顺序：

    1. 去首尾空白与结尾的点（Windows 不允许文件名以 ``.`` 或空格结尾）；
    2. **剥 恩零「店铺:角色」**（半角/全角冒号）——``哇爱旗舰店:数据员`` 的
       Session 按店铺登记，冒号后角色不能进文件名；否则 ``:`` 被下一步换成
       ``_`` 会落到错误的 ``pdd_哇爱旗舰店_数据员.json``（2026-12-09）；
    3. **去掉装饰分隔符** ``-`` ``－`` ``·`` 和空白 —— ``哇爱-旗舰店`` 和
       ``哇爱旗舰店`` 是同一个店，不该落成两个文件；
    4. 剔除 ``<>:"/\\|?*`` 与控制字符（换成 ``_``）；
    5. **补渠道前缀**（已带 ``pdd_`` 就不重复加，避免 ``pdd_pdd_xxx``）。

    空值直接报错——别名是主键，不能靠猜。

    兼容性：``哇爱-旗舰店`` / ``哇爱旗舰店`` / ``哇爱旗舰店:数据员`` /
    ``pdd_哇爱-旗舰店`` / ``pdd_哇爱旗舰店`` 都得到 ``pdd_哇爱旗舰店``，
    磁盘上只会有一个文件。

    历史文件由 :meth:`AccountStore.migrate_legacy_files` 一次性改名迁过来。
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("账号别名不能为空（例如 --account 哇爱旗舰店）")
    # 先剥掉渠道前缀再清装饰符，否则 ``pdd_哇爱`` 里的下划线可能被后续规则误伤
    prefix = CHANNEL_PREFIX + "_"
    had_prefix = text.startswith(prefix)
    if had_prefix:
        text = text[len(prefix):]
    # 恩零 子账号常写成「店铺:角色」；Session 文件只认店铺干名。
    for sep in (":", "："):
        if sep in text:
            stem = text.split(sep, 1)[0].strip()
            if stem:
                text = stem
            break
    text = _ALIAS_DECOR.sub("", text)          # 去装饰分隔符
    text = _UNSAFE_FILENAME.sub("_", text).strip(" .")
    if not text:
        raise ValueError(f"账号别名全是非法字符: {raw!r}")
    body = text[: _MAX_ALIAS_LEN - len(prefix)]
    return prefix + body


def legacy_alias(raw: str) -> str:
    """老命名（``<店铺名>.json``，无渠道前缀、保留原装饰符）的形式。

    只用于**读旧文件时兜底**，以及迁移时识别「哪些文件还没改名」。

    例：``pdd_哇爱-旗舰店`` → ``哇爱-旗舰店``；``哇爱旗舰店`` → ``哇爱旗舰店``。
    """
    text = (raw or "").strip()
    if not text:
        return ""
    prefix = CHANNEL_PREFIX + "_"
    if text.startswith(prefix):
        text = text[len(prefix):]
    text = _UNSAFE_FILENAME.sub("_", text).strip(" .")
    return text[:_MAX_ALIAS_LEN]


def mask_token(token: str | None) -> str:
    """脱敏展示：只留前后各 4 位。索引文件里也只存这个，不存原始 ``PASS_ID``。

    Cookie 本身就是凭证，别名映射表经常被截图/贴群里，所以元信息一律脱敏；
    真正可用的凭证只在 ``<别名>.json`` 里，且已被 gitignore。
    """
    if not token:
        return ""
    if len(token) <= 8:
        return "***"
    return f"{token[:4]}...{token[-4:]}"


def cookie_fingerprint(cookies: Iterable[dict[str, Any]]) -> str:
    """对 ``[(name, value), ...]`` 排序后取 SHA-1，用来判断 Cookie 是否变化。

    只算 ``name+value``：``domain``/``path``/``expires`` 变化不影响请求语义，
    把它们算进指纹会导致「服务端刷新过期时间」被误判成一次内容变化。
    """
    items = sorted(
        f"{c.get('name', '')}\x00{c.get('value', '')}" for c in cookies if c.get("name")
    )
    digest = hashlib.sha1("\n".join(items).encode("utf-8")).hexdigest()
    return digest


def merge_cookies(
    existing: Iterable[dict[str, Any]],
    incoming: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按 ``(name, domain, path)`` 三元组合并 Cookie，``incoming`` 覆盖同键旧值。

    为什么需要合并而不是直接替换：
    - CDP 从浏览器拉到的只有页面域下「可见」的 Cookie；
    - 纯接口请求会通过 ``Set-Cookie`` 拿到接口域的新值（例如 ``SUB_PASS_ID``）。
    直接用任一方覆盖，都会把另一方刷掉，结果就是隔三差五掉登录。
    """
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in existing:
        if not item.get("name"):
            continue
        key = (item["name"], item.get("domain") or "", item.get("path") or "/")
        merged[key] = {
            "name": item["name"],
            "value": item.get("value", ""),
            "domain": item.get("domain") or "",
            "path": item.get("path") or "/",
        }
    for item in incoming:
        if not item.get("name"):
            continue
        key = (item["name"], item.get("domain") or "", item.get("path") or "/")
        merged[key] = {
            "name": item["name"],
            "value": item.get("value", ""),
            "domain": item.get("domain") or "",
            "path": item.get("path") or "/",
        }
    return list(merged.values())


def _now_text() -> str:
    """本地时区的 ISO 时间（精确到秒），写进索引给人看。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def write_json_atomic(target: Path, data: Any) -> None:
    """原子写 JSON：先写同目录临时文件并 ``fsync``，再 ``os.replace`` 覆盖目标。

    为什么不用 ``Path.write_text``：进程被 kill（调度器超时、手动 Ctrl+C）时，
    直接写会把文件截断成半截 JSON，下次读取直接 ``JSONDecodeError``，
    表现为「莫名其妙掉登录」。``os.replace`` 保证读者永远看到完整内容。
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    suffix = f"{os.getpid()}.{random.randrange(1 << 20):06x}"
    tmp = target.with_name(f".{target.name}.{suffix}.tmp")
    text = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            # fsync：让数据真正落盘，而不是停在操作系统缓存里。
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


@contextmanager
def _file_lock(lock_path: Path, timeout: float = 5.0) -> Iterator[bool]:
    """跨进程互斥锁（独占创建锁文件）。``yield`` 出 True 表示真的拿到了锁。

    超时策略：等 ``timeout`` 秒后仍未拿到，就当作「上一个进程异常退出留下的陈旧锁」，
    强制删掉再抢一次；仍失败则**降级为无锁执行**并 ``yield False``。
    取舍理由：这是登录态缓存，不是账务数据，短暂竞争最坏结果是多写一次同样的内容；
    而卡死一个跑批任务的代价更高。调用方可通过返回值决定要不要告警。
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.1, float(timeout))
    fd: int | None = None
    while True:
        try:
            # O_EXCL：文件已存在就抛 FileExistsError，等价于「抢到锁」。
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                try:
                    lock_path.unlink()
                except OSError:
                    pass
                try:
                    fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except OSError:
                    fd = None
                break
            time.sleep(0.02)
    got = fd is not None
    try:
        if got:
            try:
                os.write(fd, f"pid={os.getpid()} at={_now_text()}".encode("utf-8"))
            except OSError:
                pass
        yield got
    finally:
        if got and fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                lock_path.unlink()
            except OSError:
                pass


# ────────────────────────────────────────────────────────── 账号元信息


@dataclass
class AccountMeta:
    """一个账号的**非敏感**摘要，存在索引里，可以放心贴群/贴日志。

    ``token`` 已脱敏；原始 ``PASS_ID`` 只存在于 ``<别名>.json``（gitignore）。
    """

    alias: str                       # 归整后的别名（也是文件名主干）
    display_alias: str = ""          # 用户原始写法（含中文空格等，仅用于展示）
    session_file: str = ""           # 绝对/相对路径，指向 Cookie 文件
    shop_name: str = ""              # 店铺名（人工填，便于对照飞书表）
    mall_id: str = ""                # 拼多多店铺 ID（可选，便于对账）
    token: str = ""                  # 脱敏后的 PASS_ID
    cookie_count: int = 0
    status: str = STATUS_UNKNOWN
    revision: int = 0                # 每次落盘 +1，用来观察是否真的在刷新
    updated_at: str = ""             # 最后一次写入 Cookie 的时间
    checked_at: str = ""             # 最后一次探活/请求成功的时间
    last_error: str = ""             # 最近一次失效原因（便于排查）
    cdp_url: str = ""                # 该账号对应的 Chrome 调试地址（watch 用）
    cookie_names: list[str] = field(default_factory=list)  # 只存名字，不存值

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AccountMeta":
        """宽松构造：索引里多出来的字段忽略，缺的字段用默认值（向后兼容）。"""
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


# ────────────────────────────────────────────────────────── 仓库本体


class AccountStore:
    """多账号 Session 仓库。

    目录布局::

        pdd/.pdd_sessions/
          accounts.json          # 索引：别名 → AccountMeta，含 default
          accounts.json.lock     # 写入时的跨进程锁（瞬时文件）
          哇爱旗舰店.json         # 该账号完整 Cookie（等价凭证，gitignore）
          哇爱二店.json

    典型用法::

        store = AccountStore()
        store.import_cookie_header("哇爱旗舰店", "PASS_ID=...; ...")
        client = PddClient(account="哇爱旗舰店")   # 自动指向该账号文件
    """

    def __init__(self, root: str | Path | None = None) -> None:
        # 允许传字符串：CLI / 环境变量拿到的都是 str。
        self.root = Path(root) if root is not None else resolve_store_dir()

    # -------------------------------------------------------------- 索引读写

    @property
    def index_path(self) -> Path:
        return self.root / INDEX_FILE_NAME

    @property
    def lock_path(self) -> Path:
        return self.root / f"{INDEX_FILE_NAME}.lock"

    def _read_index(self) -> dict[str, Any]:
        """读索引；文件缺失/损坏都返回空骨架（自愈优于报错）。

        损坏时不清空——留一个 ``.bak`` 副本，万一是人为手改出错还能找回。
        """
        if not self.index_path.is_file():
            return {"version": INDEX_VERSION, "default": "", "accounts": {}}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            try:
                self.index_path.replace(self.index_path.with_suffix(".json.broken"))
            except OSError:
                pass
            return {"version": INDEX_VERSION, "default": "", "accounts": {}}
        if not isinstance(data, dict):
            return {"version": INDEX_VERSION, "default": "", "accounts": {}}
        data.setdefault("version", INDEX_VERSION)
        data.setdefault("default", "")
        accounts = data.get("accounts")
        data["accounts"] = accounts if isinstance(accounts, dict) else {}
        return data

    def _write_index(self, data: dict[str, Any]) -> None:
        write_json_atomic(self.index_path, data)

    # ---------------------------------------------------------------- 路径

    def path_for(self, alias: str) -> Path:
        """别名 → Session 文件路径。路径由别名派生，业务侧不需要关心目录细节。

        **优先返回新命名（``pdd_xxx.json``）**；新文件不存在但**老文件**
        （``xxx.json``）在，就返回老文件——这样改名迁移前后都能跑，
        用户手里的旧脚本不会因为命名规则变更突然失效。
        """
        new_path = self.root / f"{normalize_alias(alias)}.json"
        if new_path.is_file():
            return new_path
        old = legacy_alias(alias)
        if old:
            old_path = self.root / f"{old}.json"
            if old_path.is_file():
                return old_path
        # 两边都没有：返回新路径，让上层按「文件不存在」报错（错误信息里是新路径）
        return new_path

    def session_path_for(self, alias: str) -> Path:
        """同 ``path_for``，名字更贴近调用方语义（Session 文件）。"""
        return self.path_for(alias)

    def exists(self, alias: str) -> bool:
        return self.path_for(alias).is_file()

    # ------------------------------------------------------------- 查询接口

    def list_accounts(self) -> list[AccountMeta]:
        """列出所有账号，按最后更新时间倒序（最近在用的排前面）。

        除索引登记过的账号外，还会扫描目录里「有文件但没登记」的
        （例如手工从别处拷进来一份 ``xxx.json``），把它们补进结果但不写盘——
        查询操作保持只读，避免误改别人的数据。
        """
        data = self._read_index()
        metas: dict[str, AccountMeta] = {}
        for alias, raw in (data.get("accounts") or {}).items():
            try:
                key = normalize_alias(alias)
            except ValueError:
                continue
            meta = AccountMeta.from_dict(raw)
            meta.alias = key
            meta.display_alias = meta.display_alias or alias
            meta.session_file = meta.session_file or str(self.path_for(key))
            metas[key] = meta

        for path in self._scan_session_files():
            alias = path.stem
            if alias in metas:
                continue
            # 未登记的孤儿文件：只读它的 Cookie 摘要，不重建完整 payload。
            meta = self._meta_from_file(alias, path)
            metas[alias] = meta

        return sorted(metas.values(), key=lambda m: m.updated_at or "", reverse=True)

    def get(self, alias: str) -> AccountMeta | None:
        key = normalize_alias(alias)
        for meta in self.list_accounts():
            if meta.alias == key:
                return meta
        return None

    def default_alias(self) -> str:
        """默认账号：索引里的 ``default`` → ``PDD_ACCOUNT`` → 空串。"""
        data = self._read_index()
        value = (data.get("default") or "").strip()
        if value:
            return value
        return (os.getenv("PDD_ACCOUNT") or "").strip()

    def set_default(self, alias: str) -> AccountMeta:
        """设置默认账号（不传 ``--account`` 时用它）。"""
        key = normalize_alias(alias)
        if not self.path_for(key).is_file():
            raise FileNotFoundError(f"账号 {key} 还没有 Session 文件: {self.path_for(key)}")
        with _file_lock(self.lock_path):
            data = self._read_index()
            data["default"] = key
            self._write_index(data)
        meta = self.get(key)
        assert meta is not None
        return meta

    def _scan_session_files(self) -> list[Path]:
        """扫描仓库目录下的 ``*.json``（排除索引本身与锁/备份文件）。"""
        if not self.root.is_dir():
            return []
        out: list[Path] = []
        for path in self.root.glob("*.json"):
            name = path.name
            if name == INDEX_FILE_NAME or name.endswith(".broken"):
                continue
            out.append(path)
        return out

    def _meta_from_file(self, alias: str, path: Path) -> AccountMeta:
        """从 Session 文件反推元信息（用于孤儿文件 / 索引丢失后的自愈）。"""
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return AccountMeta(alias=alias, session_file=str(path), status=STATUS_UNKNOWN)
        cookies = payload.get("cookies") or []
        return AccountMeta(
            alias=alias,
            display_alias=alias,
            session_file=str(path),
            shop_name=str(payload.get("shop_name") or ""),
            mall_id=str(payload.get("mall_id") or ""),
            token=mask_token(payload.get("token")),
            cookie_count=len(cookies),
            status=str(payload.get("status") or STATUS_UNKNOWN),
            revision=int(payload.get("revision") or 0),
            updated_at=str(payload.get("updated_at") or ""),
            checked_at=str(payload.get("checked_at") or ""),
            last_error=str(payload.get("last_error") or ""),
            cdp_url=str(payload.get("cdp_url") or ""),
            cookie_names=sorted({c.get("name", "") for c in cookies if c.get("name")}),
        )

    # ------------------------------------------------------------- 读写主体

    def load_payload(self, alias: str) -> dict[str, Any]:
        """读某账号的完整 Session payload（含原始 Cookie，注意别外传）。"""
        path = self.path_for(alias)
        if not path.is_file():
            raise FileNotFoundError(
                f"账号 {normalize_alias(alias)} 还没有 Session: {path}。"
                f"先导入: python -m pdd session import-cookie --account {alias} --cookie '...'"
            )
        return json.loads(path.read_text(encoding="utf-8"))

    def write_payload(
        self,
        alias: str,
        payload: dict[str, Any],
        *,
        shop_name: str | None = None,
        mall_id: str | None = None,
        status: str | None = None,
        cdp_url: str | None = None,
        error: str | None = None,
        checked: bool = False,
        merge: bool = False,
    ) -> AccountMeta:
        """把 payload 落盘并刷新索引，返回最新元信息。

        :param merge: True 时与磁盘上已有 Cookie 合并（后写覆盖同键）。
            CDP 同步场景必须开，否则浏览器里没有的接口 Cookie 会被刷掉。
        :param status: ``active`` / ``expired`` / ``unknown``；None 表示沿用旧值。
        :param checked: 是否同时刷新 ``checked_at``（探活成功/请求成功时传 True）。
        """
        key = normalize_alias(alias)
        path = self.path_for(key)
        lock_target = self.root / f"{key}.json.lock"

        with _file_lock(lock_target):
            # 无论是否 merge 都要读旧文件：revision / status / shop_name 这些元数据
            # 必须基于上一次的值累加，否则 revision 永远停在 1，也没法观察刷新节奏。
            previous: dict[str, Any] = {}
            if path.is_file():
                try:
                    previous = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    previous = {}

            cookies = list(payload.get("cookies") or [])
            if merge and previous:
                cookies = merge_cookies(previous.get("cookies") or [], cookies)


            # 保留 payload 里已有的业务标注，再被显式参数覆盖。
            body: dict[str, Any] = {
                "domain": payload.get("domain") or previous.get("domain") or "",
                "api_base": payload.get("api_base") or previous.get("api_base") or "",
                "token": payload.get("token") or previous.get("token") or "",
                "cookies": cookies,
                "shop_name": shop_name if shop_name is not None
                else str(previous.get("shop_name") or payload.get("shop_name") or ""),
                "mall_id": mall_id if mall_id is not None
                else str(previous.get("mall_id") or payload.get("mall_id") or ""),
                "status": status or str(previous.get("status") or payload.get("status") or STATUS_UNKNOWN),
                "cdp_url": cdp_url if cdp_url is not None
                else str(previous.get("cdp_url") or payload.get("cdp_url") or ""),
                "last_error": error if error is not None
                else str(previous.get("last_error") or ""),
                "updated_at": _now_text(),
                "checked_at": _now_text() if checked
                else str(previous.get("checked_at") or payload.get("checked_at") or ""),
                "revision": int(previous.get("revision") or payload.get("revision") or 0) + 1,
            }
            write_json_atomic(path, body)

        meta = self._meta_from_file(key, path)
        meta.display_alias = alias.strip() or key
        if cdp_url is not None:
            meta.cdp_url = cdp_url
        self._upsert_meta(meta)
        return meta

    def _upsert_meta(self, meta: AccountMeta) -> None:
        """把元信息写进索引（加锁，避免两个账号同时写索引互相覆盖）。"""
        with _file_lock(self.lock_path):
            data = self._read_index()
            accounts = data.setdefault("accounts", {})
            accounts[meta.alias] = meta.to_dict()
            if not data.get("default"):
                data["default"] = meta.alias
            self._write_index(data)

    def update_meta(self, alias: str, **fields: Any) -> AccountMeta | None:
        """局部更新索引里的元信息（例如标记 expired、记录 last_error）。"""
        key = normalize_alias(alias)
        with _file_lock(self.lock_path):
            data = self._read_index()
            accounts = data.setdefault("accounts", {})
            raw = dict(accounts.get(key) or {"alias": key})
            raw.update({k: v for k, v in fields.items() if v is not None})
            raw["alias"] = key
            meta = AccountMeta.from_dict(raw)
            accounts[key] = meta.to_dict()
            self._write_index(data)
        return meta

    def remove(self, alias: str) -> bool:
        """删除账号：Session 文件 + 索引条目。返回是否真的删掉了文件。"""
        key = normalize_alias(alias)
        path = self.path_for(key)
        removed = False
        if path.is_file():
            path.unlink()
            removed = True
        # 老命名文件一并清掉，避免 remove 之后还能被 legacy 兜底读回来
        old = legacy_alias(alias)
        if old:
            old_path = self.root / f"{old}.json"
            if old_path.is_file() and old_path != path:
                old_path.unlink()
                removed = True
        with _file_lock(self.lock_path):
            data = self._read_index()
            data.setdefault("accounts", {}).pop(key, None)
            # 索引里可能还留着老 key（迁移前登记的），一并清
            if old:
                data.setdefault("accounts", {}).pop(old, None)
            if data.get("default") == key:
                data["default"] = ""
            self._write_index(data)
        return removed

    def migrate_legacy_files(self, *, dry_run: bool = False) -> dict[str, Any]:
        """把**老命名**的 Session 文件与索引条目迁到 ``<渠道>_<店铺名>``。

        背景
        ----
        2026-12-07 之前文件名就是店铺名（``哇爱-旗舰店.json``），之后统一加
        渠道前缀（``pdd_哇爱-旗舰店.json``）。这个函数负责一次性把磁盘上的
        老文件改名、并同步 ``accounts.json`` 里的 key / ``session_file`` 字段。

        幂等：跑第二遍什么都匹配不到，直接返回空结果。

        :param dry_run: 只报告要改什么，不动文件。

        返回 ``{"renamed": [(老文件, 新文件)], "index_keys": [(老key, 新key)],
        "skipped": [...], "dry_run": bool}``。``skipped`` 是同名新文件已存在、
        需要人工确认的条目（不覆盖用户数据）。
        """
        report: dict[str, Any] = {
            "dry_run": dry_run,
            "renamed": [],
            "index_keys": [],
            "skipped": [],
        }
        prefix = CHANNEL_PREFIX + "_"

        # ① 改文件名
        #
        # 判定标准不是「有没有前缀」，而是 **`normalize_alias(name) != name`**：
        # 上一轮迁移产生过 ``pdd_哇爱-旗舰店.json``（有前缀但带装饰符），
        # 只看前缀会把它当「已迁移」漏掉（2026-12-07 修正）。
        if self.root.is_dir():
            for path in sorted(self.root.glob("*.json")):
                name = path.stem
                if name == INDEX_FILE_NAME.rsplit(".", 1)[0]:
                    continue  # accounts.json 本身
                try:
                    new_name = normalize_alias(name)
                except ValueError:
                    report["skipped"].append({"old": path.name, "reason": "别名清洗后为空"})
                    continue
                if new_name == name:
                    continue  # 已经是最终形态
                new_path = self.root / f"{new_name}.json"
                if new_path.exists():
                    report["skipped"].append(
                        {"old": path.name, "new": new_path.name, "reason": "目标已存在"}
                    )
                    continue
                if not dry_run:
                    path.rename(new_path)
                report["renamed"].append((path.name, new_path.name))

        # ② 改索引 key
        data = self._read_index()
        accounts = data.get("accounts") or {}
        changed = False
        for old_key in list(accounts.keys()):
            try:
                new_key = normalize_alias(old_key)
            except ValueError:
                continue
            if new_key == old_key:
                continue
            if new_key in accounts:
                report["skipped"].append(
                    {"old_key": old_key, "new_key": new_key, "reason": "索引里已有新 key"}
                )
                continue
            raw = dict(accounts.pop(old_key))
            raw["alias"] = new_key
            # session_file 指向的文件名也换掉（绝对路径保持目录不变）
            session_file = str(raw.get("session_file") or "")
            if session_file:
                raw["session_file"] = str(Path(session_file).with_name(f"{new_key}.json"))
            accounts[new_key] = raw
            report["index_keys"].append((old_key, new_key))
            changed = True
        if data.get("default"):
            try:
                fixed = normalize_alias(str(data["default"]))
            except ValueError:
                fixed = str(data["default"])
            if fixed != data["default"]:
                data["default"] = fixed
                changed = True
        if changed and not dry_run:
            data["accounts"] = accounts
            self._write_index(data)
        return report

    # ------------------------------------------------------- Cookie 头导入

    def import_cookie_header(
        self,
        alias: str,
        header: str,
        *,
        shop_name: str = "",
        mall_id: str = "",
        cdp_url: str = "",
        merge: bool = True,
    ) -> AccountMeta:
        """DevTools 里复制的 Cookie 头 → 该账号的 Session 文件。

        复用 ``import_cookies`` 的解析与强校验（必须有 ``PASS_ID``），
        这样多账号和单账号走的是同一套校验，不会出现「多账号版能导入半残 Cookie」。
        """
        # 延迟导入：``import_cookies`` 依赖 ``..client``，而 ``client`` 又导入本模块，
        # 顶层互相 import 会拿到半初始化的模块。
        from .import_cookies import parse_cookie_header, cookies_to_session_payload

        cookies = parse_cookie_header(header)
        payload = cookies_to_session_payload(cookies)
        return self.write_payload(
            alias,
            payload,
            shop_name=shop_name or None,
            mall_id=mall_id or None,
            cdp_url=cdp_url or None,
            status=STATUS_UNKNOWN,
            merge=merge,
        )

    def import_browser_cookies(
        self,
        alias: str,
        cookies: list[dict[str, Any]],
        *,
        shop_name: str = "",
        mall_id: str = "",
        cdp_url: str = "",
        merge: bool = True,
        status: str | None = None,
    ) -> AccountMeta:
        """CDP 拉到的 Cookie 列表 → Session 文件（供 watcher / sync-browser 用）。"""
        from .import_cookies import SessionImportError, cookies_to_session_payload, filter_pdd_cookies

        pdd_only = filter_pdd_cookies(cookies)
        if not pdd_only:
            raise SessionImportError("CDP 没拉到任何 pinduoduo.com 域 Cookie（浏览器是否已登录？）")
        payload = cookies_to_session_payload(pdd_only)
        return self.write_payload(
            alias,
            payload,
            shop_name=shop_name or None,
            mall_id=mall_id or None,
            cdp_url=cdp_url or None,
            status=status or STATUS_UNKNOWN,
            merge=merge,
        )
