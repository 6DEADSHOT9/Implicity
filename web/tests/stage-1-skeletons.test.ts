import { readFileSync } from "node:fs";
import { expect, it } from "vitest";
import { registry } from "../src/registry";

// Stage 1 check 3 starts from the number: the registry exposes the 39 skeletons docs/components.md lists, no more or fewer.
it("the registry exposes exactly the 39 components listed in docs/components.md", () => {
  const doc = readFileSync(new URL("../../docs/components.md", import.meta.url), "utf8");
  const listed = doc.slice(doc.indexOf("## The components"), doc.indexOf("### Features that are not separate components"));
  const names = [...listed.matchAll(/^\| ([A-Z]\w+) \|/gm)].map(([, name]) => name).filter((name) => name !== "Component");
  expect(new Set(names).size).toBe(39);
  expect([...registry.entries.keys()].sort()).toEqual([...new Set(names)].sort());
});
