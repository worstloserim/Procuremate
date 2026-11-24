import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The browser talks only to this one address (http://127.0.0.1:5173).
// Vite passes /api/<service>/... on to the right backend port and drops the prefix:
//   /api/identity/auth/login  ->  http://127.0.0.1:8001/auth/login
// So the backend needs no CORS. Later the Nginx gateway does the same job (DESIGN.md section 13).
const to = (port) => ({
  target: `http://127.0.0.1:${port}`,
  changeOrigin: true,
  // [a-z0-9_]: service names may contain digits (p2p), same as the Nginx rules
  rewrite: (path) => path.replace(/^\/api\/[a-z0-9_]+/, ""),
});

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api/identity": to(8001),
      "/api/knowledge": to(8002),
      "/api/chat": to(8003),
      "/api/support": to(8004),
      "/api/p2p": to(8005),
    },
  },
});
