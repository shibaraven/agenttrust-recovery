import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// /agents/* (runtime, network, manifest, site actions) is served unchanged from public/.
// /v1 and /health go to the FastAPI service (same origin in production via the reverse proxy).
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 8700,
    proxy: {
      "/v1": "http://127.0.0.1:8710",
      "/health": "http://127.0.0.1:8710",
    },
  },
  build: { outDir: "dist", emptyOutDir: true, sourcemap: false },
});
