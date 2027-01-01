/** A cold visit's compressed download is measured from the build, as nginx would send it. */
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { gzipSync } from "node:zlib";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { inspectDependencies, readDependencyProject } from "../../scripts/dependency-boundaries";
import { documentAssets, startupCosts } from "../../scripts/startup-budget";
import { readStartupManifest, startupPreloadScript } from "../../scripts/startup-preload";

const manifest = {
  catalogs: { en: { scripts: ["/assets/en.js"], styles: [] } },
  routes: [
    { pattern: "^/models/[^/]+/?$", scripts: ["/assets/model.js"], styles: ["/assets/model.css"] },
    { pattern: "^/?$", scripts: ["/assets/library.js"], styles: [] },
  ],
};
const html = `<!doctype html><head>
<script defer src="/locale-shell.js"></script>
<script type="module" crossorigin src="/assets/index.js"></script>
<link rel="modulepreload" crossorigin href="/assets/shell.js">
<link rel="stylesheet" crossorigin href="/assets/index.css">
<link rel="manifest" href="/manifest.webmanifest">
</head>`;

let dist: string;
const files = {
  "assets/index.js": "a".repeat(10_000),
  "assets/shell.js": "b".repeat(20_000),
  "assets/index.css": "c".repeat(3_000),
  "assets/en.js": "d".repeat(4_000),
  "assets/model.js": "e".repeat(5_000),
  "assets/model.css": "f".repeat(6_000),
  "assets/library.js": "g".repeat(7_000),
};
type AssetName = keyof typeof files;
const compressed = (...names: AssetName[]) =>
  names.reduce((total, name) => total + gzipSync(files[name], { level: 5 }).length, 0) / 1024;

beforeEach(() => {
  dist = mkdtempSync(join(tmpdir(), "startup-budget-"));
  mkdirSync(join(dist, "assets"));
  for (const [name, source] of Object.entries(files)) writeFileSync(join(dist, name), source);
  writeFileSync(join(dist, "index.html"), html);
  writeFileSync(join(dist, "startup-preload.js"), startupPreloadScript(manifest));
});
afterEach(() => rmSync(dist, { recursive: true, force: true }));

describe("startup budget", () => {
  it("reads the assets the document loads before any script runs", () => {
    expect(documentAssets(html)).toEqual([
      "/assets/index.js",
      "/assets/shell.js",
      "/assets/index.css",
    ]);
  });

  it("reads back the manifest a startup script carries", () => {
    expect(readStartupManifest(startupPreloadScript(manifest))).toEqual(manifest);
  });

  it("counts every file a cold visit to the route downloads", () => {
    const [cost] = startupCosts(dist, { "/models/1": 1 });
    const expected = compressed(
      "assets/index.js",
      "assets/shell.js",
      "assets/index.css",
      "assets/en.js",
      "assets/model.js",
      "assets/model.css",
    );

    expect(cost.kib).toBeCloseTo(expected, 1);
    expect(cost.budgetKib).toBe(1);
  });

  it("fails for a budgeted URL that no route opens", () => {
    expect(() => startupCosts(dist, { "/printers": 1 })).toThrow(
      "startup_budget_without_route: /printers",
    );
  });
});

describe("Model startup", () => {
  const started = new Set(["src/components/model-detail/client-view.tsx"]);

  beforeAll(() => {
    const { edges } = inspectDependencies(readDependencyProject(resolve(__dirname, "../..")));
    for (const file of started)
      for (const edge of edges)
        if (
          edge.from === file &&
          !edge.typeOnly &&
          (edge.kind === "static" || edge.kind === "reexport")
        )
          started.add(edge.target);
  });

  it("keeps the plate editor off the initial Model route", () => {
    expect(started).toContain("src/components/model-detail/slice-action.tsx");
    expect(started).not.toContain("src/features/slicing/workspace.tsx");
    expect(started).not.toContain("src/features/slicing/plate.ts");
  });

  it("leaves the send dialog out of the code a Model's page starts with", () => {
    expect(started).toContain("src/components/model-detail/revision-delivery-actions.tsx");
    expect(started).not.toContain("src/components/model-detail/send-to-buttons.tsx");
  });
});
