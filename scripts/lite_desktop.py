"""恩零 Windows 桌面控制台。主线程绘制状态，领单、绑定验证和托盘事件通过队列回传。"""
# tkinter 负责原生窗口、表单和提示框，无需安装浏览器或启动本地网页服务。
import tkinter as tk
from tkinter import messagebox
# queue 与 threading 让网络操作离开界面线程，Event 只在任务间隙停止领单。
from queue import Queue, Empty
from threading import Thread, Event
# logging 接收执行器已经脱敏的运行事件，time 用单调时钟安排升级检查。
import logging
import time
# sys 与 subprocess 生成带引号的登录启动命令，winreg 仅访问当前用户的启动项。
import sys
import subprocess
import winreg
# tempfile 在原目录原子保存表单，urlsplit 校验网关地址，避免凭据被发往非 HTTPS 端点。
from tempfile import TemporaryDirectory
# pathlib 将临时文件夹名称转换为可组合的系统路径。
from pathlib import Path
from urllib.parse import urlsplit
# python-dotenv 在保留其他业务配置的前提下更新四个绑定字段。
from dotenv import dotenv_values, set_key
# Pillow 绘制品牌图标，pystray 提供 Windows 通知区域图标与菜单。
from PIL import Image, ImageDraw, ImageFont
import pystray
import executor

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
ENTRY = "EnlingLite"
BLUE, INK, MUTED, BG = "#315bff", "#101828", "#53627a", "#f4f7fc"
FIELDS = [("TASKHUB_BASE_URL", "企业调度中心 HTTPS 地址"), ("DEVICE_ID", "设备编号"),
          ("TASKHUB_TOKEN", "企业网关令牌"), ("TASKHUB_UPDATE_WORKER_KEY", "设备更新密钥")]


def _startup(root, enable=None):
    command = subprocess.list2cmdline([sys.executable, str(root / "launch.py"), "--tray"])
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                        winreg.KEY_READ if enable is None else winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            existing = winreg.QueryValueEx(key, ENTRY)[0]
        except FileNotFoundError:
            existing = ""
        if enable is True:
            winreg.SetValueEx(key, ENTRY, 0, winreg.REG_SZ, command)
        elif enable is False and existing == command:
            winreg.DeleteValue(key, ENTRY)
        return existing == command


def _bind(root, data):
    # 先用设备计划接口同时确认两种密钥，验证失败不能破坏之前可用的配置。
    url = urlsplit(data["TASKHUB_BASE_URL"])
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.path.strip("/")
            or url.query or url.fragment or len(data["TASKHUB_UPDATE_WORKER_KEY"]) < 24
            or any(not v or any(c in v for c in ("\n", "\r", "'", "\\", "${")) for v in data.values())):
        raise ValueError("请核对 HTTPS 根地址、编号和密钥格式")
    with executor.requests.get(data["TASKHUB_BASE_URL"].rstrip("/") + "/api/plugins/device/plan",
            params={"device": data["DEVICE_ID"]}, timeout=12, allow_redirects=False,
            headers={"X-Auth-Token":data["TASKHUB_TOKEN"],"X-Update-Key":data["TASKHUB_UPDATE_WORKER_KEY"]}) as response:
        if response.status_code != 200 or not isinstance(response.json(), list):
            raise ValueError("设备认证失败")
    config = root / ".env"
    with TemporaryDirectory(dir=root) as folder:
        stage = Path(folder) / "binding.env"
        stage.write_bytes(config.read_bytes() if config.exists() else b"")
        for key, value in {**data, "ENLING_PLUGIN_SYNC":"1",
                           "ENLING_WHEELHOUSE":(root / ".venv/plugin-wheels").as_posix()}.items():
            set_key(str(stage), key, value)
        stage.replace(config)


def _show(root, update, hidden=False):
    executor.ROOT = root
    window = tk.Tk()
    window.title("恩零 · 设备执行器")
    window.geometry("760x575")
    window.minsize(680, 550)
    window.configure(bg=BG)
    window.option_add("*Font", "{Microsoft YaHei UI} 10")
    events, stop, check = Queue(), Event(), Event()
    state = {"busy":False, "exit":False, "restart":False, "tray":False, "binding":False}

    class _Feed(logging.Handler):
        def emit(self, record):
            if record.name in ("root", "plugin_agent"):
                events.put(("log", self.format(record)))

    feed = _Feed()
    logging.getLogger().addHandler(feed)
    logging.getLogger().setLevel(logging.INFO)

    def label(parent, text, size=10, color=INK, bold=False):
        return tk.Label(parent, text=text, bg=parent["bg"], fg=color,
                        font=("Microsoft YaHei UI",size,"bold" if bold else "normal"))

    def button(parent, text, command, primary=False):
        return tk.Button(parent, text=text, command=command, relief="flat", bd=0,
                         padx=14, pady=7, cursor="hand2", bg=BLUE if primary else "#edf2ff",
                         fg="white" if primary else BLUE, activebackground="#dce6ff")

    bar = tk.Frame(window, bg="white", padx=26, pady=15)
    bar.pack(fill="x")
    mark = label(bar," N⁰ ",15,"white",True)
    mark.configure(bg=BLUE)
    mark.pack(side="left")
    label(bar,"  恩零",16,INK,True).pack(side="left")
    label(bar,"    设备执行器   v"+executor.VERSION,10,MUTED).pack(side="left")
    login = tk.BooleanVar()
    try:
        login.set(_startup(root))
    except OSError:
        pass

    def autostart():
        try:
            _startup(root, login.get())
        except OSError:
            login.set(not login.get())
            messagebox.showerror("启动设置", "无法修改当前用户的启动项。")

    tk.Checkbutton(bar,text="登录 Windows 时启动",variable=login,command=autostart,
                   bg="white",fg=MUTED,activebackground="white").pack(side="right")
    box = tk.Frame(window,bg="white",padx=22,pady=18)
    box.pack(fill="x",padx=24,pady=(22,12))
    status = label(box,"未绑定设备",17,INK,True)
    status.pack(anchor="w")
    detail = label(box,"",10,MUTED)
    detail.pack(anchor="w",pady=(5,15))
    actions = tk.Frame(box,bg="white")
    actions.pack(fill="x")
    panel = tk.Frame(window,bg="white",padx=22,pady=16)
    panel.pack(fill="both",expand=True,padx=24,pady=(0,20))
    heading = tk.Frame(panel,bg="white")
    heading.pack(fill="x")
    label(heading,"运行记录",12,INK,True).pack(side="left")
    count = label(heading,"本次启动  ·  成功 0   失败 0",10,MUTED)
    count.pack(side="right")
    totals = {"成功":0, "失败":0}
    log = tk.Text(panel,bg="white",fg=MUTED,relief="flat",height=10,spacing3=6,state="disabled")
    log.pack(fill="both",expand=True,pady=(12,0))

    def write(text):
        log.configure(state="normal")
        log.insert("end",time.strftime("%H:%M:%S   ")+text+"\n")
        if int(log.index("end").split(".")[0]) > 202:
            log.delete("1.0","2.0")
        log.see("end")
        log.configure(state="disabled")

    def worker():
        deadline = 0
        def idle(hub, device):
            nonlocal deadline
            if check.is_set() or time.monotonic() >= deadline:
                check.clear()
                deadline = time.monotonic()+3600
                try:
                    if update(hub, device, executor.VERSION):
                        events.put(("restart",))
                        return True
                    events.put(("log","未发现更高版本"))
                except Exception:
                    events.put(("log","升级检查未通过，继续使用当前版本"))
            return stop.is_set()
        try:
            def report(status, *details):
                events.put(("result" if status in totals else "status",status,*details))
            executor._main(stop, report, idle)
        except (Exception,SystemExit) as exc:
            events.put(("log","执行服务停止，请检查设备配置 · "+type(exc).__name__))
        finally:
            events.put(("done",))

    def toggle():
        if state["binding"] or state["exit"]:
            return
        if state["busy"]:
            stop.set()
            start.configure(state="disabled")
            status.configure(text="正在等待当前操作完成")
            return
        config=dotenv_values(root / ".env")
        if not all(config.get(k) for k,_ in FIELDS):
            bind()
            return
        stop.clear()
        state["busy"]=True
        start.configure(text="停止接单")
        settings.configure(state="disabled")
        upgrade.configure(state="normal")
        status.configure(text="正在连接")
        detail.configure(text="设备  ·  "+config["DEVICE_ID"]+"     "+config["TASKHUB_BASE_URL"])
        Thread(target=worker,daemon=True).start()

    def bind():
        if state["busy"] or state["binding"]:
            return
        dialog=tk.Toplevel(window)
        dialog.title("绑定企业设备")
        dialog.configure(bg="white",padx=26,pady=20)
        dialog.transient(window)
        dialog.grab_set()
        config=dotenv_values(root / ".env")
        inputs={}
        for key,title in FIELDS:
            label(dialog,title).pack(anchor="w",pady=(9,3))
            field=tk.Entry(dialog,width=46,relief="solid",bd=1,show="●" if key in ("TASKHUB_TOKEN","TASKHUB_UPDATE_WORKER_KEY") else "")
            field.pack(ipady=6)
            # 更换网关必须重新输入两项凭据，不能向新站点转发旧密钥。
            if not field["show"]:
                field.insert(0,config.get(key) or "")
            inputs[key]=field
        def save():
            data={key:field.get().strip() for key,field in inputs.items()}
            state["binding"]=True
            confirm.configure(state="disabled",text="正在验证")
            def verify():
                try:
                    _bind(root,data)
                    ok=True
                except Exception:
                    ok=False
                events.put(("bound",dialog,confirm,ok))
            Thread(target=verify,daemon=True).start()
        confirm=button(dialog,"验证并绑定",save,True)
        confirm.pack(fill="x",pady=(20,0))
        dialog.protocol("WM_DELETE_WINDOW",lambda: None if state["binding"] else dialog.destroy())

    def quit_app():
        state["exit"]=True
        if state["busy"]:
            stop.set()
            status.configure(text="当前操作结束后退出")

    def request_check():
        check.set()
        write("已安排在下一次空闲时检查更新")

    start=button(actions,"开始接单",toggle,True)
    start.pack(side="left")
    settings=button(actions,"绑定设备",bind)
    settings.pack(side="left",padx=8)
    upgrade=button(actions,"检查更新",request_check)
    upgrade.pack(side="left")
    upgrade.configure(state="disabled")
    button(actions,"退出",quit_app).pack(side="right")

    image=Image.new("RGB",(64,64),BLUE)
    draw=ImageDraw.Draw(image)
    try:
        font=ImageFont.truetype("arialbd.ttf",39)
    except OSError:
        font=ImageFont.load_default()
    draw.text((32,32),"N⁰",font=font,fill="white",anchor="mm")
    window.iconphoto(True, _photo(image))
    tray=pystray.Icon("EnlingLite",image,"恩零执行器",pystray.Menu(
        pystray.MenuItem("打开控制台",lambda:events.put(("show",)),default=True),
        pystray.MenuItem("退出",lambda:events.put(("exit",)))))
    def tray_ready(icon):
        icon.visible=True
        events.put(("tray",))
    try:
        tray.run_detached(setup=tray_ready)
    except OSError:
        write("系统托盘不可用，关闭窗口时将最小化。")
    # 托盘未就绪时只最小化，保证 Explorer 异常时仍能找回窗口。
    window.protocol("WM_DELETE_WINDOW",lambda: window.withdraw() if state["tray"] else window.iconify())

    def pump():
        while True:
            try:
                kind,*args=events.get_nowait()
            except Empty:
                break
            if kind=="log":
                write(args[0])
            elif kind=="result":
                totals[args[0]]+=1
                count.configure(text=f"本次启动  ·  成功 {totals['成功']}   失败 {totals['失败']}")
            elif kind=="status" and not stop.is_set():
                status.configure(text="  ·  ".join(args))
                tray.title="恩零执行器 · "+args[0]
            elif kind=="done":
                state["busy"]=False
                status.configure(text="已停止接单")
                tray.title="恩零执行器 · 已停止"
                start.configure(text="开始接单",state="normal")
                settings.configure(state="normal")
                upgrade.configure(state="disabled")
            elif kind=="bound":
                dialog,confirm,ok=args
                state["binding"]=False
                if ok:
                    dialog.destroy()
                    toggle()
                else:
                    confirm.configure(text="验证并绑定",state="normal")
                    messagebox.showerror("绑定失败","请检查 HTTPS 地址、设备编号、令牌和设备密钥。",parent=dialog)
            elif kind=="tray":
                state["tray"]=True
                if hidden and state["busy"]:
                    window.withdraw()
            elif kind=="show":
                window.deiconify()
                window.lift()
            elif kind=="exit":
                quit_app()
            elif kind=="restart":
                state["restart"]=not state["exit"]
                quit_app()
        if state["exit"] and not state["busy"] and not state["binding"]:
            tray.stop()
            window.destroy()
            return
        window.after(120,pump)

    window.after(50,toggle)
    window.after(120,pump)
    window.mainloop()
    logging.getLogger().removeHandler(feed)
    return state["restart"]


def _photo(image):
    # ImageTk 将 Pillow 图像转换成 Tk 可用的原生窗口图标。
    from PIL import ImageTk
    return ImageTk.PhotoImage(image)
