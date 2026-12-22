# pdd-anti-content HTTP 服务镜像：Node + jsdom 执行 fbeZ 生成器。
FROM node:24-bookworm-slim

ARG NPM_REGISTRY=
ENV NODE_ENV=production \
    PDD_ANTI_HOST=0.0.0.0 \
    PDD_ANTI_PORT=8080

WORKDIR /app

# 先装依赖再拷贝业务代码，依赖变化少时可以利用 Docker 构建缓存。
COPY package.json package-lock.json ./
RUN if [ -n "$NPM_REGISTRY" ]; then \
      npm ci --omit=dev --no-audit --no-fund --registry="$NPM_REGISTRY"; \
    else \
      npm ci --omit=dev --no-audit --no-fund; \
    fi

# 只拷贝运行必需内容；analysis/evidence/tests 不进入镜像。
COPY generator ./generator
COPY service ./service

USER node
EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:8080/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["node", "service/server.js"]
