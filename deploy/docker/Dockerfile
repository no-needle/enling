# Server 构建与 Worker 分离。Server 执行调度，Windows Worker 保留浏览器和本地会话。
FROM python:3.12-slim AS server
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/taskhub
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY apps ./apps
COPY common ./common
COPY doudian ./doudian
COPY pdd ./pdd
COPY tmall ./tmall
COPY taskhub_server ./taskhub_server
RUN mkdir -p /var/lib/taskhub /var/log/taskhub \
    && chown 10001:10001 /var/lib/taskhub /var/log/taskhub
USER 10001:10001
EXPOSE 8088
CMD ["python", "-m", "taskhub_server", "--host", "0.0.0.0", "--port", "8088"]

# Vite 只在构建阶段使用 Node。运行阶段由 Nginx 提供静态文件和同源转发。
FROM node:22-alpine AS web-build
WORKDIR /src
COPY web/taskhub-admin/package.json web/taskhub-admin/package-lock.json ./
RUN npm ci
COPY web/taskhub-admin/ ./
RUN npm run build

FROM nginx:stable-alpine AS web
COPY deploy/docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=web-build /src/dist /usr/share/nginx/html
