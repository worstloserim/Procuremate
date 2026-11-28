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

// P2.5 (owner decision Q11): every build gets an id. It is compiled into the app (__BUILD_ID__) and written to
// dist/version.json. An open tab checks version.json now and then; a different id means a newer app is deployed,
// so the tab shows "A new version of FinanceFlow is available - Reload" (components/UpdateBar.jsx).
const BUILD_ID = `${Date.now().toString(36)}`;

function versionFile() {
  return {
    name: "financeflow-version-file",
    apply: "build",
    generateBundle() {
      this.emitFile({ type: "asset", fileName: "version.json", source: JSON.stringify({ build: BUILD_ID }) });
    },
  };
}

export default defineConfig({
  plugins: [react(), versionFile()],
  define: { __BUILD_ID__: JSON.stringify(BUILD_ID) },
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
