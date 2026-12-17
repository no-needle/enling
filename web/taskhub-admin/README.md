# TaskHub 管理前端（Vue 3）

前端使用 Vite、Vue 3 和 Element Plus。生产管理后台为 `https://taskhub.waai.space/`。公网 Nginx 经内网穿透将请求转到 Docker 的 `web` 容器，容器内 Nginx 提供静态文件，并同源转发 API 和 WebSocket。 [生产管理后台](https://taskhub.waai.space/) · [TaskHub 生产部署与运维](../../docs/TaskHub环境安装与部署.md#server)

日常使用只需在登录页输入用户名和密码。后台默认连接当前网站。旧版如果误把用户名保存为服务地址，新版首次打开时会清空错误地址和配套的网关令牌，保留已有登录状态。

需要切换环境时，在登录页或后台右上角打开「高级设置」。服务地址只填协议、主机和可选端口，例如 `https://taskhub.example.com`，不要追加 `/admin` 或 `/api`。HTTPS 页面只接受 HTTPS 地址。仅在使用网关鉴权时勾选「使用网关令牌」，不要填登录密码。切换站点不会沿用旧站点的登录凭据。要回到当前网站，点击「恢复默认设置」后点「保存设置」。

任务管理页面路径为 `/dispatch`，Worker 领单路径为 `/dispatch/next`。任务页建立 `wss://taskhub.waai.space/api/ws` 连接并携带令牌。验收可在浏览器开发者工具中检查握手是否返回 101，再确认任务列表随事件刷新。排查时避免复制含令牌的完整请求 URL。

## 本地开发

先在仓库根目录运行 `python -m taskhub_server`。随后进入 `web/taskhub-admin` 执行以下命令。

```bash
npm ci
npm run dev
```

打开 `http://127.0.0.1:5173`。Vite 默认将 API 和 WebSocket 代理到 `http://127.0.0.1:8088`。已有原生 Windows 后端使用其他端口时，对齐 `vite.config.js` 中的代理目标即可联调。

总览使用 `@element-plus/icons-vue` 显示状态和操作图标。任务概况统计当前任务，执行趋势按北京时间统计有结果的执行批次，重跑单独计次。旧网关的渠道队列需要进入列表勾选后复制，本地队列可按渠道和店铺直接取任务。
