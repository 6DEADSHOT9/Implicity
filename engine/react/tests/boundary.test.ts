import { ESLint } from "eslint";
import process from "node:process";
import { describe, expect, it } from "vitest";

const root = process.cwd();
const probes = [
  'import "../../../web/src/renderer"',
  'import "../../web/src/renderer"',
  'import "../../../api/src/implicity_api/main"',
  'import "../../../web/src/components/chat/Thread"',
  'import "../../../chat/x"',
  'import "../../memory/x"',
  'import "../../../hermes/x"',
  'import "../../../web/src/components/ai-elements/message"',
  'import "@implicity/web"',
  'import "@implicity/chat"',
  'import "@implicity/memory"',
  'import "@implicity/hermes"',
  'export * from "../../../web/src/renderer"',
  'await import("../../../web/src/renderer")',
  'import "../../../web"',
  'import "../../../web/"',
  'import "../../../api"',
  'import "@/components/ui/button"',
  'import "@/registry/ChangeNotice"',
  'import "@implicity/web/src/renderer"',
  'const web = require("../../../web")',
];

describe("engine React import boundary", () => {
  it.each(probes)("rejects %s", async (source) => {
    const eslint = new ESLint({ cwd: root });
    const [result] = await eslint.lintText(source, { filePath: "src/boundary-probe.ts" });
    expect(result.errorCount).toBeGreaterThan(0);
  });
});
