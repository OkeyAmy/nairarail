import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const apiTarget = process.env.NAIRARAIL_API ?? "http://127.0.0.1:8790";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  define: {
    global: "globalThis",
  },
  server: {
    port: 5173,
    proxy: {
      "/v1": { target: apiTarget, changeOrigin: true },
      "/health": { target: apiTarget, changeOrigin: true },
      "/app/config.json": { target: apiTarget, changeOrigin: true },
      "/r": { target: apiTarget, changeOrigin: true },
    },
    // Allow importing repo docs/*.md?raw for the built-in Guide reader.
    fs: { allow: [".."] },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
