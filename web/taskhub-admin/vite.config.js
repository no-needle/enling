import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 开发态把 /api、/tasks、/dispatch、/task-* 代理到本仓 FastAPI（默认 8088）
export default defineConfig({
  plugins: [vue()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    allowedHosts: ['.waai.space'],
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8088',
        changeOrigin: true,
        ws: true,
      },
      '/tasks': { target: 'http://127.0.0.1:8088', changeOrigin: true },
      // /dispatch 是任务管理页面，只有其子路径属于调度 API。
      '^/dispatch/': { target: 'http://127.0.0.1:8088', changeOrigin: true },
      '/task-statuses': { target: 'http://127.0.0.1:8088', changeOrigin: true },
      '/task-status': { target: 'http://127.0.0.1:8088', changeOrigin: true },
      '/health': { target: 'http://127.0.0.1:8088', changeOrigin: true },
    },
  },
})
