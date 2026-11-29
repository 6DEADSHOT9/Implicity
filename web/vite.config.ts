import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";
import { resolveConfig } from "vite";
import { callerAddress } from "./proxy-identity";

type ProxyRequest = { setHeader: (name: string, value: string) => void; removeHeader: (name: string) => void };

const defaults = await resolveConfig({ configFile: false }, "serve");

export default {
  envDir: "..",
  plugins: [tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    fs: { deny: [...defaults.server.fs.deny, "**/data/**"] },
    // The API tells this machine from another device by the address named here, and believes it only
    // because of the proxy secret. Only the host gate's traffic is named as this machine.
    proxy: { "/api": {
      target: process.env.VITE_API_TARGET ?? "http://127.0.0.1:8000",
      configure: (proxy: { on: (event: "proxyReq", listener: (request: ProxyRequest, incoming: { headers: Record<string, string | string[] | undefined>; socket: { remoteAddress?: string } }) => void) => void }) => proxy.on("proxyReq", (request, incoming) => {
        const proof = incoming.headers["x-implicity-host-gate"];
        request.removeHeader("x-implicity-host-gate");
        request.removeHeader("x-implicity-proxy-secret");
        if (process.env.IMPLICITY_PROXY_SECRET) request.setHeader("x-implicity-proxy-secret", process.env.IMPLICITY_PROXY_SECRET);
        request.setHeader("x-forwarded-for", callerAddress(typeof proof === "string" ? proof : undefined, incoming.socket.remoteAddress ?? "", process.env.IMPLICITY_HOST_GATE_SECRET));
      }),
    } },
  },
  build: { rollupOptions: { input: { gallery: "index.html", preview: "preview.html", chat: "chat.html" } } },
};
