# 同一个版本用于 MeshCentral 服务和恩零签发桌面会话的 CLI。
ARG TASKHUB_MESH_VERSION=1.3.2

# Server 构建与 Worker 分离。Server 执行调度，Windows Worker 保留浏览器和本地会话。
FROM python:3.12-slim AS server-deps
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/taskhub
COPY taskhub_server/requirements.txt ./requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip if [ -n "$PIP_INDEX_URL" ]; then pip install -i "$PIP_INDEX_URL" -r requirements.txt; else pip install -r requirements.txt; fi
# 两个 Server 共用依赖层，源码和提交号变化不会使 pip、apt 或 MeshCtrl 重新安装。
RUN mkdir -p /var/lib/taskhub /var/log/taskhub && chown 10001:10001 /var/lib/taskhub /var/log/taskhub
EXPOSE 8088
CMD ["python", "-m", "taskhub_server", "--host", "0.0.0.0", "--port", "8088"]

FROM server-deps AS server
COPY sdks/signed/src/enling_plugins.py sdks/signed/src/enling_runtime.py ./
# 调度中心只需要配置、日志和设备管理，镜像不带业务 SDK 或工作区入口。
COPY sdks/core/src/taskhub_core/ ./taskhub_core/
COPY sdks/gateway/src/taskhub_gateway/ ./taskhub_gateway/
COPY sdks/contracts/src/taskhub_contracts/ ./taskhub_contracts/
COPY sdks/job-names/src/taskhub_contracts/__init__.py ./taskhub_contracts/
COPY taskhub_server ./taskhub_server
ARG TASKHUB_BUILD_REVISION=
LABEL org.opencontainers.image.revision=$TASKHUB_BUILD_REVISION
# 版本写入镜像文件，容器运行时的环境变量无法替代它。
RUN printf '%s\n' "$TASKHUB_BUILD_REVISION" > /opt/taskhub/.build-revision
USER 10001:10001

# npm 安装对应版本的官方 CLI 与 JavaScript 依赖，运行镜像只拿 Node 和已安装的包。
FROM node:24-bookworm-slim AS meshctrl-build
ARG TASKHUB_MESH_VERSION
# git archive 不含本地 tgz。用始终存在的文件配合通配符，让无离线包的构建按固定版本安装。
COPY deploy/docker/Dockerfile _meshcentral-*.tgz /tmp/
RUN --mount=type=cache,target=/root/.npm \
    pkg="/tmp/_meshcentral-${TASKHUB_MESH_VERSION}.tgz"; \
    if [ ! -f "$pkg" ]; then pkg="meshcentral@${TASKHUB_MESH_VERSION}"; fi; \
    npm install --prefix /opt/taskhub-meshctrl --omit=dev --ignore-scripts --no-audit --no-fund "$pkg"
# 该版官方 CLI 默认跳过证书和主机名校验。容器部署在发送凭据前必须校验证书链和目标主机。
RUN node -e 'const fs = require("node:fs"); \
    const file = "/opt/taskhub-meshctrl/node_modules/meshcentral/meshctrl.js"; \
    const source = fs.readFileSync(file, "utf8"); \
    const permissive = "{ rejectUnauthorized: false, checkServerIdentity: onVerifyServer }"; \
    if (!source.includes(permissive)) throw new Error("请复核该版 MeshCtrl 的 TLS 校验设置"); \
    fs.writeFileSync(file, source.replaceAll(permissive, "{ rejectUnauthorized: true }"));'

FROM server-deps AS server-meshcentral
USER root
# Debian slim 运行 Node 需要 C++ 运行库，公网 HTTPS 使用可信 CA。
ARG APT_MIRROR=https://mirrors.aliyun.com
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; fi
RUN apt-get update \
    && apt-get install -y --no-install-recommends libstdc++6 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=meshctrl-build /usr/local/bin/node /usr/local/bin/node
COPY --from=meshctrl-build /opt/taskhub-meshctrl /opt/taskhub-meshctrl
USER 10001:10001
# 在最终镜像内校验 Node 的运行库以及 CLI 文件可读，构建时即可发现依赖问题。
RUN test -r /opt/taskhub-meshctrl/node_modules/meshcentral/meshctrl.js && node --version
# CLI 校验完成后只复制应用目录，两种镜像共享同一份代码和健康检查版本。
COPY --from=server /opt/taskhub/ /opt/taskhub/
ARG TASKHUB_BUILD_REVISION=
LABEL org.opencontainers.image.revision=$TASKHUB_BUILD_REVISION

# 复用官方入口与数据目录，只加入恩零分享页的自动连接和快照脚本。
FROM ghcr.io/ylianst/meshcentral:${TASKHUB_MESH_VERSION} AS meshcentral
COPY taskhub_server/meshcentral/taskhub-desktop.js /opt/taskhub-mesh-web/scripts/custom.js

# Vite 只在构建阶段使用 Node。运行阶段由 Nginx 提供静态文件和同源转发。
FROM node:22-alpine AS web-build
WORKDIR /src
COPY web/taskhub-admin/package.json web/taskhub-admin/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY web/taskhub-admin/ ./
RUN npm run build

FROM nginx:stable-alpine AS web
COPY deploy/docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=web-build /src/dist /usr/share/nginx/html
ARG TASKHUB_BUILD_REVISION=
LABEL org.opencontainers.image.revision=$TASKHUB_BUILD_REVISION
