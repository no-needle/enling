"""交互桌面的按需缩略图。独立线程不占任务槽，也不与业务请求共享连接。"""

# hashlib 判断压缩后的图像是否变化，io 在内存生成 JPEG。
import hashlib
import io
# os 读取设备配置，threading 让调度器退出时能中断等待。
import os
import threading

# requests 仅向已配置的服务端传输图片，不跟随重定向。
import requests


def _capture():
    # Pillow 的 ImageGrab 读取 Windows 主屏。延迟加载让无桌面环境仍可领单。
    from PIL import ImageGrab

    with ImageGrab.grab() as image:
        image.thumbnail((640, 640))
        stream = io.BytesIO()
        image.convert("RGB").save(stream, "JPEG", quality=55)
        return stream.getvalue()


def _preview_loop(client, device, stop, key):
    active = False
    previous = ""
    with requests.Session() as session:
        while not stop.is_set():
            try:
                image = _capture() if active else b""
                digest = hashlib.sha256(image).hexdigest() if image else ""
                response = session.post(
                    client.base_url + "/api/heartbeat/preview",
                    params={"device": device, "digest": digest},
                    headers={"X-Auth-Token": client.token, "X-Update-Key": key},
                    data=image if digest != previous else b"", timeout=(3, 5), allow_redirects=False,
                )
                response.raise_for_status()
                reply = response.json()
                was_active, active = active, reply["active"]
                previous = digest if active and reply.get("cached") else ""
                # 首次收到订阅时立即截图。空闲仅查询订阅，不读取屏幕。
                delay = 0 if active and not was_active else (3 if active else 8)
            except Exception:
                # 锁屏、网络异常或旧 Server 均不得拖慢调度器，也不记录屏幕内容。
                active, previous, delay = False, "", 20
            stop.wait(delay)


def _start_preview(client, device):
    stop = threading.Event()
    key = os.getenv("TASKHUB_UPDATE_WORKER_KEY", "").strip()
    if os.name == "nt" and len(key) >= 24 and os.getenv("TASKHUB_PREVIEW", "1") != "0":
        # 内网调度常用 HTTP。仅预览选用已配置的同一网关 HTTPS 备用线路，不改变领单路径。
        if not getattr(client, "base_url", "").startswith("https://"):
            client = getattr(client, "_backup", None)
        if not getattr(client, "base_url", "").startswith("https://"):
            return stop
        threading.Thread(target=_preview_loop, args=(client, device, stop, key),
                         name="desktop-preview", daemon=True).start()
    return stop
