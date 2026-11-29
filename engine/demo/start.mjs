import { spawn } from "node:child_process";
import fixedPorts from "./ports.json" with { type: "json" };
import { fileURLToPath } from "node:url";

// The environment can move the demo, so parallel acceptance runs each get their own.
const ports = { host: Number(process.env.DEMO_HOST_PORT ?? fixedPorts.host), app: Number(process.env.DEMO_APP_PORT ?? fixedPorts.app) };
const cwd = fileURLToPath(new URL("./", import.meta.url));
const root = fileURLToPath(new URL("../../", import.meta.url));
const vite = fileURLToPath(new URL("./node_modules/vite/bin/vite.js", import.meta.url));
const processes = [
  spawn("uv", [
    "run", "--no-sync", "--package", "implicity-engine-demo", "uvicorn",
    "implicity_engine_demo.host:app", "--host", "127.0.0.1", "--port", String(ports.host),
  ], { cwd: root, stdio: "inherit" }),
  spawn(process.execPath, [vite, "--config", "vite.config.ts"], { cwd, stdio: "inherit" }),
];

let stopping = false;
function stop() {
  if (stopping) return;
  stopping = true;
  for (const child of processes) child.kill("SIGTERM");
}

for (const child of processes) {
  child.on("error", (error) => { console.error(error.message); stop(); });
  child.on("exit", (code) => {
    if (!stopping && code !== 0) process.exitCode = code ?? 1;
    stop();
  });
}
process.on("SIGINT", stop);
process.on("SIGTERM", stop);
