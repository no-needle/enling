# TaskHub 管理前端（Vue 3）

前端使用 Vite、Vue 3 和 Element Plus。生产环境由 Docker 构建静态文件，使用 `web` 容器的 Nginx 同源转发 API 和 WebSocket。操作员访问环境配置中的 HTTPS 入口。 [TaskHub 生产部署与运维](../../docs/TaskHub-Docker部署.md)

## 本地开发

先在仓库根目录运行 `python -m taskhub_server`。随后进入 `web/taskhub-admin` 执行以下命令。

```bash
npm ci
npm run dev
```

打开 `http://127.0.0.1:5173`。Vite 默认将 API 和 WebSocket 代理到 `http://127.0.0.1:8088`。已有原生 Windows 后端使用其他端口时，对齐 `vite.config.js` 中的代理目标即可联调。
