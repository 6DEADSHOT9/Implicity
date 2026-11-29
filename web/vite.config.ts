import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";
import { resolveConfig } from "vite";

const defaults = await resolveConfig({ configFile: false }, "serve");

export default {
  envDir: "..",
  plugins: [tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    fs: { deny: [...defaults.server.fs.deny, "**/data/**"] },
    // The API tells this machine from another device by the address named here, and believes it only
    // because of the secret. Published only on this machine (compose), every caller is this machine.
    proxy: { "/api": {
      target: process.env.VITE_API_TARGET ?? "http://127.0.0.1:8000",
      configure: (proxy: { on: (event: "proxyReq", listener: (request: { setHeader: (name: string, value: string) => void; removeHeader: (name: string) => void }, incoming: { socket: { remoteAddress?: string } }) => void) => void }) => proxy.on("proxyReq", (request, incoming) => {
        request.removeHeader("x-implicity-proxy-secret");
        if (process.env.IMPLICITY_PROXY_SECRET) request.setHeader("x-implicity-proxy-secret", process.env.IMPLICITY_PROXY_SECRET);
        request.setHeader("x-forwarded-for", process.env.IMPLICITY_PROXY_PUBLISHED_ON_HOST_ONLY === "true" ? "127.0.0.1" : incoming.socket.remoteAddress ?? "");
      }),
    } },
  },
  build: { rollupOptions: { input: { gallery: "index.html", preview: "preview.html", chat: "chat.html" } } },
};
