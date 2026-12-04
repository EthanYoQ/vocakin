import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// 开发时把 /api 转给本地 FastAPI（uv run python -m vocakin 默认 7860 端口）
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:7860" } },
});
