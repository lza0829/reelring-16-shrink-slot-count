import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    proxy: {
      "/api": {
        target: process.env.VITE_API_TARGET || "http://127.0.0.1:12600",
        changeOrigin: true,
      },
    },
  },
  preview: {
    host: true,
    port: 7600,
    proxy: {
      "/api": {
        target: process.env.VITE_API_TARGET || "http://127.0.0.1:12600",
        changeOrigin: true,
      },
    },
  },
});
