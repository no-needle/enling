# TaskHub 管理前端（Vue 3）

前端使用 Vite、Vue 3 和 Element Plus。生产管理后台为 `https://taskhub.waai.space/`。公网 Nginx 经内网穿透将请求转到 Docker 的 `web` 容器，容器内 Nginx 提供静态文件，并同源转发 API 和 WebSocket。 [生产管理后台](https://taskhub.waai.space/) · [TaskHub 生产部署与运维](../../docs/TaskHub环境安装与部署.md#server)

打开后台后，直接用管理员分配的用户名和密码登录。接口请求和实时推送都连接当前网站。升级后浏览器会自动清除旧的服务地址和网关令牌。以前连接过其他站点的用户需要重新登录。

任务管理页面路径为 `/dispatch`，Worker 领单路径为 `/dispatch/next`。任务页建立 `wss://taskhub.waai.space/api/ws` 连接并携带令牌。验收可在浏览器开发者工具中检查握手是否返回 101，再确认任务列表随事件刷新。排查时避免复制含令牌的完整请求 URL。

## 本地开发

先在仓库根目录运行 `python -m taskhub_server`。随后进入 `web/taskhub-admin` 执行以下命令。

```bash
npm ci
npm run dev
```

打开 `http://127.0.0.1:5173`。Vite 默认将 API 和 WebSocket 代理到 `http://127.0.0.1:8088`。已有原生 Windows 后端使用其他端口时，对齐 `vite.config.js` 中的代理目标即可联调。

总览使用 `@element-plus/icons-vue` 显示状态和操作图标。任务概况统计当前任务，执行趋势按北京时间统计有结果的执行批次，重跑单独计次。旧网关的渠道队列需要进入列表勾选后复制，本地队列可按渠道和店铺直接取任务。

「服务器内存」每 30 秒读取一次 `/api/admin/server-memory`。默认展示整机占用率，点击「Server 容器」查看该容器的用量和峰值。Windows Docker Desktop 需要[接入整机采集](../../docs/TaskHub环境安装与部署.md#host-memory)，采集器断开时页面保留历史，不用虚拟机数据补位。
