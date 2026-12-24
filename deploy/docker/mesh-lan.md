# 远程桌面内网入口

从 https://taskhub.waai.space 打开远程桌面，允许浏览器访问本地网络。弹窗标题显示当前线路。仅管理电脑需要信任内网站点证书，Worker 无需安装。未授权、证书不可信或 2 秒内探测失败时使用公网。内网 8 秒内未连上或连接后 10 秒未回报状态时也会切到公网。

43 上的独立容器 taskhub-mesh-lan 使用 taskhub_meshcentral 网络。重建时将 mesh-lan.conf 放到 D:\TaskHubConfig，将 taskhub_server/meshcentral/taskhub-desktop.js 和站点证书 site.pem、私钥 site.key 放到 D:\TaskHubConfig\mesh-lan，限制目录读取权限。仅在容器不存在时执行以下命令。

```powershell
docker run -d --name taskhub-mesh-lan --restart unless-stopped --network taskhub_meshcentral -p 10.1.0.43:19443:443 -v D:\TaskHubConfig\mesh-lan:/tls:ro -v D:\TaskHubConfig\mesh-lan.conf:/etc/nginx/conf.d/default.conf:ro taskhub-lan-proxy:local
```

本地镜像 taskhub-lan-proxy:local 来自现有 Web 的 Nginx 镜像。更新脚本后同步复制到上述目录。站点证书须包含 IP 10.1.0.43，仅用于服务器认证。到期前更换并重载 Nginx。管理电脑只接收公钥证书 mesh-lan.cer，核对 SHA256 与服务器一致后导入当前用户受信任根目录。访问 https://10.1.0.43:19443/taskhub-probe 应返回 ok。切换线路只影响管理页到 43 的连接。
