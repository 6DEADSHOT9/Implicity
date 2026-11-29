import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";
import { resolveConfig } from "vite";

type ProxyRequest = { setHeader: (name: string, value: string) => void; removeHeader: (name: string) => void };
type Incoming = { socket: { remoteAddress?: string } };

const defaults = await resolveConfig({ configFile: false }, "serve");

// The API tells this machine from another device by the address named here, and believes it only
// because of the secret. Published only on this machine's loopback (compose), every caller is this
// machine, containers on it included (ADR 0030). The tool server (/mcp) is deliberately not proxied.
const toApi = {
  target: process.env.VITE_API_TARGET ?? "http://127.0.0.1:8000",
  configure: (proxy: { on: (event: "proxyReq", listener: (request: ProxyRequest, incoming: Incoming) => void) => void }) => proxy.on("proxyReq", (request, incoming) => {
    request.removeHeader("x-implicity-proxy-secret");
    if (process.env.IMPLICITY_PROXY_SECRET) request.setHeader("x-implicity-proxy-secret", process.env.IMPLICITY_PROXY_SECRET);
    request.setHeader("x-forwarded-for", process.env.IMPLICITY_PROXY_PUBLISHED_ON_HOST_ONLY === "true" ? "127.0.0.1" : incoming.socket.remoteAddress ?? "");
  }),
};

export default {
  envDir: "..",
  plugins: [tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    fs: { deny: [...defaults.server.fs.deny, "**/data/**"] },
    proxy: { "/api": toApi, "/consent": toApi },
  },
  build: { rollupOptions: { input: { gallery: "index.html", preview: "preview.html", chat: "chat.html" } } },
};
