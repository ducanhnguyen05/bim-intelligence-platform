/// <reference types="vitest/config" />
import { defineConfig } from "vite";

// Content-Security-Policy: the page may only talk to its own origin.
// This is the technical guarantee behind "your IFC file never leaves your computer":
// even a bug or a dependency cannot send data to another host.
// 'wasm-unsafe-eval' is required to compile WebAssembly (web-ifc).
const csp = [
  "default-src 'self'",
  "script-src 'self' 'wasm-unsafe-eval'",
  "worker-src 'self' blob:",
  "connect-src 'self'",
  "img-src 'self' data: blob:",
  "style-src 'self' 'unsafe-inline'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
].join("; ");

// Note: we deliberately do NOT send COOP/COEP (cross-origin isolation). With isolation on,
// web-ifc switches to its multithreaded build, whose Emscripten pthread workers are started as
// classic scripts and fail once Vite bundles web-ifc as an ES module ("Cannot use import
// statement outside a module"). Single-threaded web-ifc is reliable; multithreading is a
// documented future optimization (docs/limitations.md).
const headers = {
  "Content-Security-Policy": csp,
  "Referrer-Policy": "no-referrer",
};

// Signed-in features talk to the Django backend on the same origin (/api), proxied in development and
// preview. Production serves the built app and /api from one origin behind a reverse proxy.
const backend = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";
const proxy = { "/api": { target: backend, changeOrigin: false } };

export default defineConfig({
  server: { headers, proxy },
  preview: { headers, proxy },
  build: { target: "es2022", sourcemap: true, chunkSizeWarningLimit: 8000 },
  worker: { format: "es" },
  // Vitest runs only the unit tests; tests/e2e is Playwright's.
  test: { include: ["tests/unit/**/*.test.ts"] },
});
