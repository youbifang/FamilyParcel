import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  // 后台由 API 统一挂在 /admin/，资源路径必须是 /admin/assets/...，
  // 否则浏览器会去前台的 /assets/ 找后台的 js/css，得到 404 白屏。
  base: '/admin/',
  plugins: [react(), tailwindcss()],
  server: { host: true, port: 5174 },
  build: { outDir: 'dist', emptyOutDir: true },
})
