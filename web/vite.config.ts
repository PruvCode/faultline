import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const api = process.env.FAULTLINE_API ?? "http://127.0.0.1:4400";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { host: "127.0.0.1", port: 4410, proxy: { "/api": api } },
  // The server's CSP is `font-src 'self'`, so nothing may be inlined as a data: URI.
  build: { outDir: "dist", assetsInlineLimit: 0, target: "es2022" },
});
