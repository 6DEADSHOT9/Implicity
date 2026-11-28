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
    // xfwd names the real caller, so the API can tell this machine from another device behind the proxy.
    proxy: { "/api": { target: process.env.VITE_API_TARGET ?? "http://127.0.0.1:8000", xfwd: true } },
  },
  build: { rollupOptions: { input: { gallery: "index.html", preview: "preview.html", chat: "chat.html" } } },
};
