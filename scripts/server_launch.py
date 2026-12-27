"""Windows 调度中心启动入口。首次仅在回环地址开放一次性初始化页，管理界面与 API 共用端口。"""
import os  # 兼容已有服务端环境变量。
import secrets  # 为每台主机单独生成网关和签名密钥。
import webbrowser  # 打开系统默认浏览器。
import threading  # 等待服务完成启动后再打开浏览器。
from pathlib import Path  # 业务数据独立于可替换的程序目录。
from http.server import BaseHTTPRequestHandler, HTTPServer  # 仅用于首次本机配置。
from urllib.parse import parse_qs  # 解析管理员表单。
import uvicorn  # 运行现有 ASGI 管理 API。
from fastapi.responses import FileResponse  # Vue 路由刷新时返回入口页。
from fastapi.staticfiles import StaticFiles  # 只开放构建后的静态目录。

ROOT=Path(__file__).resolve().parent

def _initialize():
    # 浏览器必须持有随机路径，同时验证 Origin，防止其他网页抢先设置本机管理员。
    path="/"+secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def do_GET(self):
            if self.path!=path:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            # no-referrer 会让浏览器在表单 POST 时发送 Origin: null，导致下方同源检查误拒。
            # same-origin 保留本机提交来源，跨站仍不发送含一次性路径的 Referer。
            self.send_header("Referrer-Policy","same-origin")
            self.send_header("Content-Security-Policy","form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write("""<!doctype html><title>恩零 · 初始化</title>
<style>body{background:#f4f7fd;color:#132345;font:16px Microsoft YaHei}form{max-width:420px;margin:10vh auto;background:white;padding:40px;border-radius:22px;box-shadow:0 15px 60px #20387810}b{color:#315bff}input,button{display:block;width:100%;padding:14px;box-sizing:border-box;margin:14px 0;border:1px solid #dde4f0;border-radius:10px}button{background:#315bff;color:white;cursor:pointer}</style>
<form method=post><b>N⁰　恩零</b><h2>设置调度中心管理员</h2><p>本机使用 SQLite 启动。登录后可在服务器配置中连接企业数据库、设置网关令牌和局域网访问。</p>
账号<input value=admin readonly>管理员密码<input type=password name=password required minlength=12 maxlength=128 autocomplete=new-password placeholder="至少 12 位">
<button>初始化并打开调度中心</button></form>""".encode())
        def do_POST(self):
            if self.path!=path or self.headers.get("Origin")!=origin:
                return self.send_error(403)
            size=int(self.headers.get("Content-Length",0))
            if not 0<size<4096:
                return self.send_error(400)
            pwd=parse_qs(self.rfile.read(size).decode()).get("password",[""])[0].strip()
            if not 12<=len(pwd)<=128:
                return self.send_error(400)
            os.environ["TASKHUB_ADMIN_PASSWORD"]=pwd
            self.send_response(200)
            self.send_header("Content-Type","text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("正在启动，请在自动打开的页面登录。此标签页可以关闭。".encode())
    with HTTPServer(("127.0.0.1",0),Handler) as http:
        origin="http://127.0.0.1:"+str(http.server_port)
        print("请在本机浏览器打开",origin+path)
        webbrowser.open(origin+path)
        while not os.environ.get("TASKHUB_ADMIN_PASSWORD"):
            http.handle_request()

def _web(app):
    # API 路由优先匹配，静态资源限定在 public 下，不允许读取配置或源文件。
    app.mount("/assets",StaticFiles(directory=ROOT/"public/assets"))
    @app.get("/enling.svg",include_in_schema=False)
    def _logo():
        return FileResponse(ROOT/"public/enling.svg")
    @app.get("/{route:path}",include_in_schema=False)
    def _index(route:str):
        from fastapi import HTTPException  # 未知接口保持 404，避免返回 HTML 误判成功。
        if route.split("/")[0] in {"api","dispatch","tasks","heartbeat"}:
            raise HTTPException(404)
        return FileResponse(ROOT/"public/index.html",headers={"Cache-Control":"no-store"})
    return app

def _run():
    import msvcrt  # Windows 字节锁阻止重复启动和运行中替换。
    from taskhub_server.app import server_options as options
    lock=(ROOT/".server.lock").open("a+b")
    msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    data=ROOT.parent/"ServerData"
    data.mkdir(exist_ok=True)
    os.chdir(data)
    options._FILE=data/"server.json"
    os.environ["TASKHUB_SEED"]="0"
    os.environ["TASKHUB_DB_PATH"]=str(data/"hub.db")
    os.environ["TASKHUB_ADMIN_USER"]="admin"
    os.environ.pop("TASKHUB_ADMIN_PASSWORD",None)
    options._apply()
    if not options._FILE.exists():
        options._save({"TASKHUB_TOKEN":secrets.token_urlsafe(40),"TASKHUB_JWT_SECRET":secrets.token_urlsafe(48),
                       "TASKHUB_DB_BACKEND":"sqlite","TASKHUB_HOST":"127.0.0.1","TASKHUB_PORT":"8088"})
        options._apply()
    if not os.getenv("TASKHUB_TOKEN") or not os.getenv("TASKHUB_JWT_SECRET"):
        raise RuntimeError("安全配置缺失，请恢复服务器配置备份")
    # 更换数据源时再次提供空库初始化口令，已存在账号的密码由原有 IAM 保留。
    marker=data/"initialized"
    target=[os.getenv("TASKHUB_"+k,"") for k in ("DB_BACKEND","MYSQL_HOST","MYSQL_DATABASE","MYSQL_PORT")]
    if not marker.exists() or marker.read_text("utf8")!=repr(target) or (target[0]=="sqlite" and not (data/"hub.db").exists()):
        _initialize()
    os.environ.setdefault("TASKHUB_ADMIN_PASSWORD",secrets.token_urlsafe(48))
    from taskhub_server.app.main import app
    host=os.getenv("TASKHUB_HOST","127.0.0.1")
    port=int(os.getenv("TASKHUB_PORT","8088"))
    url="http://"+("127.0.0.1" if host=="0.0.0.0" else host)+":"+str(port)
    server=uvicorn.Server(uvicorn.Config(_web(app),host=host,port=port))
    def _open():
        import time  # 等待数据库初始化及端口绑定完成。
        while not server.started:
            time.sleep(.2)
        marker.write_text(repr(target),"utf8")
        os.environ.pop("TASKHUB_ADMIN_PASSWORD",None)
        webbrowser.open(url)
    threading.Thread(target=_open,daemon=True).start()
    server.run()

if __name__=="__main__":
    try:
        _run()
    except (Exception,SystemExit):
        input("启动失败，请检查端口、数据库连接和 ServerData 配置。按回车退出。")
        raise

