import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { allowedHostsFromEnv } from "./viteHosts";

const allowedHosts = allowedHostsFromEnv(process.env.VITE_ALLOWED_HOSTS);

export default defineConfig({
  plugins: [react()],
  server: {
    ...(allowedHosts ? { allowedHosts } : {}),
    proxy: {
      "/api": {
        target: process.env.VITE_API_PROXY_TARGET ?? "http://127.0.0.1:8000",
        changeOrigin: false
      }
    }
  },
  test: {
    environment: "jsdom",
    globals: true
  }
});
