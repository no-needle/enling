#!/usr/bin/env python3
"""
临时分析脚本：抖店罗盘 video_ref（k1. 前缀）能否离线还原为数值 video_id。

对已知 ref ↔ video_id 样本做 base64url 解码，并在全偏移上搜索 id 的多种编码形态；
附带 Snowflake 位域解读。不访问外网、不落盘 Cookie/凭据。
"""

# base64：标准与 URL 安全变体解码，并尝试补齐 padding
import base64
# binascii：十六进制展示原始字节
import binascii
# math：log2 用于香农熵
import math
# re：从可打印片段中提取疑似十进制数字串
import re
# struct：按大端/小端解析固定宽度无符号整数
import struct
# sys：stdout 编码与退出码
import sys
# collections.Counter：字节频度统计
from collections import Counter
# typing：类型标注
from typing import Iterable


# 已知 API 对照样本：entity_by_ref 返回 entity.video.video_id
KNOWN_PAIRS: list[tuple[str, int | None]] = [
    (
        "k1.EmNqNZRph1ECmLB-R02NARG8LEl5ZO7Mvam9VDNT-D8e38_aiQ",
        7690593719306143909,
    ),
    ("k1.MCcA5KDR9p3PbjB7ZtROv2lEGevUkUrzcsR3qeNo12zGY5dVag", None),
    ("k1.zqTdIpR7Ez0X8DkrCpCt7a90tCUGlSy2kRes6o6OdNACLsEV4A", None),
]

# 抖音 Snowflake 常见布局（与 Twitter 类雪花不同，用于解释性拆解）
SNOWFLAKE_TOTAL_BITS = 64
SNOWFLAKE_TS_BITS = 41
SNOWFLAKE_DC_BITS = 5
SNOWFLAKE_WORKER_BITS = 5
SNOWFLAKE_SEQ_BITS = 12
# 已知纪元：2016-09-26 00:00:00 UTC（毫秒），业界常用对齐值
SNOWFLAKE_EPOCH_MS = 1473811200000


def strip_prefix(s: str) -> str:
    """去掉 k1. 协议前缀，得到载荷字符串。"""
    if s.startswith("k1."):
        return s[3:]
    return s


def b64url_decode_primary(payload: str) -> tuple[str, bytes]:
    """
    优先用 urlsafe_b64decode（与 JWT/Base64URL 一致），并尝试 0~3 个 '=' padding。
    若全部失败则回退到标准 b64（-/_ 替换为 +/）。
    """
    for pad in ("", "=", "==", "==="):
        t = payload + pad
        try:
            return (f"urlsafe+pad{len(pad)}", base64.urlsafe_b64decode(t))
        except Exception:
            pass
    std = payload.replace("-", "+").replace("_", "/")
    for pad in ("", "=", "==", "==="):
        t = std + pad
        try:
            return (f"std+pad{len(pad)}", base64.b64decode(t))
        except Exception:
            pass
    raise ValueError("无法 base64 解码载荷")


def entropy_hint(data: bytes) -> float:
    """香农熵（比特/字节），高熵更像随机密文。"""
    if not data:
        return 0.0
    c = Counter(data)
    n = len(data)
    return -sum((count / n) * math.log2(count / n) for count in c.values())


def printable_ratio(data: bytes) -> float:
    """可打印 ASCII 占比。"""
    if not data:
        return 0.0
    printable = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13))
    return printable / len(data)


def video_id_to_bytes(video_id: int) -> dict[str, bytes]:
    """将 video_id 转为 BE/LE uint64 与十进制 ASCII。"""
    return {
        "uint64_be": struct.pack(">Q", video_id),
        "uint64_le": struct.pack("<Q", video_id),
        "ascii": str(video_id).encode("ascii"),
    }


def find_subseq(haystack: bytes, needle: bytes) -> list[int]:
    """返回 needle 在 haystack 中所有起始偏移。"""
    out: list[int] = []
    start = 0
    while True:
        i = haystack.find(needle, start)
        if i < 0:
            break
        out.append(i)
        start = i + 1
    return out


def xor_search(haystack: bytes, video_id: int, key_len: int = 1) -> list[str]:
    """
    对每个 8 字节窗口，尝试用窗口内 key_len 字节循环 XOR 后与目标 uint64 BE/LE 比较。
    仅报告命中（用于排除「单字节 XOR 藏 id」的简单情况）。
    """
    hits: list[str] = []
    if len(haystack) < 8:
        return hits
    target_be = struct.pack(">Q", video_id)
    target_le = struct.pack("<Q", video_id)
    for off in range(0, len(haystack) - 7):
        chunk = haystack[off : off + 8]
        for k in range(min(key_len, len(chunk))):
            key_byte = chunk[k]
            xored = bytes(b ^ key_byte for b in chunk)
            if xored == target_be:
                hits.append(f"偏移 {off}: 以 chunk[{k}]={key_byte:#04x} 单字节 XOR → 匹配 uint64 BE")
            if xored == target_le:
                hits.append(f"偏移 {off}: 以 chunk[{k}]={key_byte:#04x} 单字节 XOR → 匹配 uint64 LE")
    # 相邻双字节 key：取 off 与 off+1 作为 repeating 2-byte key
    for off in range(0, len(haystack) - 7):
        chunk = haystack[off : off + 8]
        if len(chunk) < 2:
            continue
        key2 = chunk[0:2]
        xored = bytes(chunk[i] ^ key2[i % 2] for i in range(8))
        if xored == target_be:
            hits.append(f"偏移 {off}: 2-byte key chunk[0:2]={key2.hex()} → 匹配 uint64 BE")
        if xored == target_le:
            hits.append(f"偏移 {off}: 2-byte key chunk[0:2]={key2.hex()} → 匹配 uint64 LE")
    return hits[:20]


def scan_uint64_at_offsets(data: bytes, video_id: int) -> list[str]:
    """在每个偏移解析 8 字节 BE/LE uint64，看是否等于 video_id。"""
    lines: list[str] = []
    for off in range(0, max(0, len(data) - 7)):
        be = struct.unpack_from(">Q", data, off)[0]
        le = struct.unpack_from("<Q", data, off)[0]
        if be == video_id:
            lines.append(f"偏移 {off}: 原生 uint64 BE = {video_id}")
        if le == video_id:
            lines.append(f"偏移 {off}: 原生 uint64 LE = {video_id}")
    return lines


def decode_snowflake(video_id: int) -> list[str]:
    """按多种常见布局拆解 id，并估算 UTC 时间（仅解释用，不对 ref 编码做推断）。"""
    lines: list[str] = []
    lines.append(f"video_id hex: {video_id:#018x}")
    lines.append(f"video_id 二进制(64): {video_id:064b}")
    # 抖音 aweme_id 常见解读：高 32 位为 Unix 秒，低 32 位为自增/随机（与 ref 载荷无直接关系）
    hi32 = video_id >> 32
    lo32 = video_id & 0xFFFFFFFF
    lines.append(f"高 32 位 = {hi32}（常作 Unix 秒）, 低 32 位 = {lo32}")
    from datetime import datetime, timezone

    try:
        dt_hi = datetime.fromtimestamp(hi32, tz=timezone.utc)
        lines.append(f"若高 32 位为 Unix 秒: UTC ≈ {dt_hi.isoformat()}")
    except (OSError, OverflowError, ValueError) as e:
        lines.append(f"高 32 位时间换算失败: {e}")
    seq_mask = (1 << SNOWFLAKE_SEQ_BITS) - 1
    worker_mask = (1 << SNOWFLAKE_WORKER_BITS) - 1
    dc_mask = (1 << SNOWFLAKE_DC_BITS) - 1

    seq = video_id & seq_mask
    worker = (video_id >> SNOWFLAKE_SEQ_BITS) & worker_mask
    dc = (video_id >> (SNOWFLAKE_SEQ_BITS + SNOWFLAKE_WORKER_BITS)) & dc_mask
    ts_part = video_id >> (SNOWFLAKE_SEQ_BITS + SNOWFLAKE_WORKER_BITS + SNOWFLAKE_DC_BITS)

    lines.append(
        f"布局假设 41+5+5+12: ts={ts_part} dc={dc} worker={worker} seq={seq}"
    )
    ts_ms = ts_part + SNOWFLAKE_EPOCH_MS
    from datetime import datetime, timezone

    try:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
        lines.append(f"若纪元={SNOWFLAKE_EPOCH_MS}: UTC ≈ {dt.isoformat()} ({ts_ms} ms)")
    except (OSError, OverflowError, ValueError) as e:
        lines.append(f"时间戳换算失败: {e}")

    # 也尝试「高 42 位为毫秒」等变体（部分文档写法不同）
    for ts_bits in (41, 42):
        shift = SNOWFLAKE_TOTAL_BITS - ts_bits
        ts_v = video_id >> shift
        ts_ms_v = ts_v + SNOWFLAKE_EPOCH_MS
        try:
            dt = datetime.fromtimestamp(ts_ms_v / 1000.0, tz=timezone.utc)
            lines.append(f"备选: 高 {ts_bits} 位 ts={ts_v} → UTC {dt.isoformat()}")
        except (OSError, OverflowError, ValueError):
            pass
    return lines


def looks_like_block_cipher(data: bytes) -> str:
    """启发式：块对齐、熵、可打印占比。"""
    n = len(data)
    block_aligned = n % 16 == 0
    ent = entropy_hint(data)
    pr = printable_ratio(data)
    notes = [
        f"长度 {n} {'为' if block_aligned else '非'} 16 对齐",
        f"熵 {ent:.2f} bit/byte",
        f"可打印 {pr:.1%}",
    ]
    return "; ".join(notes)


def analyze_pair(full: str, video_id: int | None) -> dict[str, object]:
    """分析单条 ref，返回结构化结果供 main 汇总结论。"""
    payload = strip_prefix(full)
    method, raw = b64url_decode_primary(payload)

    result: dict[str, object] = {
        "ref_preview": f"{full[:16]}...{full[-8:]}",
        "decode_method": method,
        "raw_len": len(raw),
        "raw_hex": binascii.hexlify(raw).decode(),
        "structure_hint": looks_like_block_cipher(raw),
        "id_hits": [],
    }

    if video_id is None:
        return result

    forms = video_id_to_bytes(video_id)
    hits: list[str] = []

    for label, needle in forms.items():
        for off in find_subseq(raw, needle):
            hits.append(f"直接子串 [{label}] @ 偏移 {off}")

    hits.extend(scan_uint64_at_offsets(raw, video_id))
    hits.extend(xor_search(raw, video_id))

    ascii_digits = re.findall(rb"\d{10,22}", raw)
    vid_ascii = forms["ascii"]
    if vid_ascii in raw:
        hits.append("ASCII 十进制串（已在 direct 中）")
    else:
        for n in ascii_digits:
            if n == vid_ascii:
                hits.append(f"独立 ASCII 数字子串: {n.decode()}")

    result["id_hits"] = hits
    result["snowflake"] = decode_snowflake(video_id)
    return result


def print_report(pairs: Iterable[tuple[str, int | None]]) -> bool:
    """
    打印完整报告。返回 known 样本是否在载荷中找到 video_id 的任何形态。
    """
    found_known = False

    print("Douyin Compass video_ref 离线结构分析（含已知对照）\n")

    for full, vid in pairs:
        print("=" * 72)
        print(f"ref: {full[:24]}...{full[-12:]}")
        if vid is not None:
            print(f"已知 video_id: {vid}")
        r = analyze_pair(full, vid)
        print(f"Base64URL 解码: {r['decode_method']}, {r['raw_len']} 字节")
        print(f"hex: {r['raw_hex']}")
        ascii_view = "".join(chr(b) if 32 <= b < 127 else "." for b in bytes.fromhex(r["raw_hex"]))
        print(f"ascii: {ascii_view}")
        print(r["structure_hint"])

        hits = r.get("id_hits") or []
        if vid is not None:
            print("\n--- 在解码载荷中搜索 video_id ---")
            if hits:
                found_known = True
                for h in hits:
                    print(f"  命中: {h}")
            else:
                print("  未命中: uint64 BE/LE 任意偏移、ASCII 十进制、单/双字节 XOR 启发式")

            print("\n--- Snowflake 结构（video_id）---")
            for line in r.get("snowflake", []):
                print(f"  {line}")
        print()

    return found_known


def main() -> int:
    found = print_report(KNOWN_PAIRS)

    print("=" * 72)
    print("结论:")
    if not found:
        print(
            "已知对照样本的解码载荷中未发现 video_id=7690593719306143909 "
            "的 uint64（BE/LE）、ASCII 数字串，也未命中邻近字节的简单 XOR。"
        )
        print(
            "载荷长度与熵特征更像加密/随机 token（非明文打包的雪花 id）。"
        )
        print("离线从 k1.* ref 反推 video_id：当前证据不支持；需调用 entity_by_ref。")
    else:
        print("在对照样本中发现 id 编码痕迹，值得进一步收集多样本验证离线算法。")
    return 0


if __name__ == "__main__":
    sys.exit(main())