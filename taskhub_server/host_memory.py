"""读取当前操作系统的物理内存。Windows 宿主机可直接运行此文件，不依赖 Docker 或业务配置。

Docker Desktop 的 Linux 内核只能看到虚拟机。Windows 采集器由计划任务运行，
只把时间和内存字节数写入独立目录，Linux 容器只读该目录，无需开放端口。
"""

# argparse 允许用同一入口执行安装自检或常驻采样。
import argparse
# json 在两个操作系统之间传递整数，避免受本地小数点和容量单位影响。
import json
# pathlib 读取内核计数，原子替换同一目录的快照文件。
from pathlib import Path
# sys 区分 Windows 原生接口与 Linux 的 /proc 文件。
import sys
# tempfile 为每次写入创建独立文件，容器不会读到只写了一半的 JSON。
from tempfile import NamedTemporaryFile
# time 记录采样时间，并控制采样间隔。
import time


def _physical_memory():
    """返回当前内核看到的物理总量、可用量，单位均为字节。"""
    if sys.platform == "win32":
        # ctypes 直接调用 Windows 的 GlobalMemoryStatusEx。按 MEMORYSTATUSEX 的字段宽度
        # 保留整块缓冲区，避免用 32 位整数截断超过 4 GiB 的内存值。
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                ("remaining", ctypes.c_uint64 * 5),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError()
        return status.total, status.available

    # MemAvailable 已包含可回收缓存，直接减 MemFree 会把可回收缓存计入占用。
    info = Path("/proc/meminfo").read_text(encoding="ascii")
    fields = {line.split()[0]: int(line.split()[1]) * 1024 for line in info.splitlines()
              if line.startswith(("MemTotal:", "MemAvailable:"))}
    return fields["MemTotal:"], fields["MemAvailable:"]


def _write_sample(directory, now):
    total, available = _physical_memory()
    if total <= 0 or not 0 <= available <= total:
        raise ValueError("Windows 物理内存计数越界")
    data = {"source": "windows", "ts": now, "used": total - available, "total": total}
    directory.mkdir(parents=True, exist_ok=True)
    # 写入或关文件时都可能碰上磁盘已满。提前记下临时文件，失败时也能清理干净。
    stream = NamedTemporaryFile(dir=directory, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(json.dumps(data).encode("ascii"))
        # Windows 在文件关闭后才允许替换。短暂的文件占用不会损坏上一份成功采样。
        temporary.replace(directory / "memory.json")
    finally:
        temporary.unlink(missing_ok=True)


def _main():
    parser = argparse.ArgumentParser(description="向 TaskHub 只读共享目录写入 Windows 整机内存")
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--once", action="store_true", help="采集一次，失败时以非零状态退出")
    args = parser.parse_args()
    if sys.platform != "win32" or not args.directory.is_absolute():
        parser.error("请在 Windows 宿主机运行，并指定独立目录的绝对路径")
    while True:
        try:
            _write_sample(args.directory, int(time.time()))
        except (OSError, ValueError):
            # 安装自检要准确报告失败。常驻运行遇到短时占用则重试，Server 自行识别过期采样。
            if args.once:
                raise
        if args.once:
            return
        time.sleep(10)


if __name__ == "__main__":
    _main()
