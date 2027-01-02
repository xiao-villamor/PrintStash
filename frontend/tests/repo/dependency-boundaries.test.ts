/** Enforce migrated ownership through resolved dependencies, including type and lazy edges. */
import { execFileSync, spawnSync } from "node:child_process";
import { resolve, join } from "node:path";
import { copyFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { RuleTester } from "oxlint/plugins-dev";
import { afterEach, describe, expect, it } from "vitest";
import {
  workerGlobals,
  initialModules,
  inspectDependencies,
  readDependencyProject,
  MIGRATION_EXCEPTIONS,
  type DependencyProject,
} from "../../scripts/dependency-boundaries";

function project(files: Record<string, string>): DependencyProject {
  return {
    files: new Map(Object.entries(files)),
    aliases: { "@/*": ["./src/*"] },
    packages: [
      {
        name: "@printstash/ui",
        directory: "packages/ui",
        exports: { ".": "./src/index.ts", "./*": "./src/components/*.tsx" },
      },
      {
        name: "@printstash/domain",
        directory: "packages/domain",
        exports: { ".": "./src/index.ts", "./format": "./src/format.ts" },
      },
    ],
  };
}
function inspect(files: Record<string, string>) {
  return inspectDependencies(project(files), []);
}
function edge(from: string, target: string, source: string) {
  return inspect({ [from]: source, [target]: "export const value = 1;" });
}

const workspaceRoots: string[] = [];
function workspaceFixture(packages: string[], declaration: string) {
  const root = mkdtempSync(join(tmpdir(), "printstash-dependencies-"));
  workspaceRoots.push(root);
  writeFileSync(join(root, "pnpm-workspace.yaml"), declaration);
  for (const name of packages) {
    mkdirSync(join(root, "packages", name), { recursive: true });
    writeFileSync(join(root, "packages", name, "package.json"), JSON.stringify({ name }));
  }
  return root;
}

describe("initialModules", () => {
  it("follows only the entry's synchronous module graph", () => {
    const source = project({
      "src/entry.ts":
        'import "./actions"; import type { Spec } from "./spec"; void import("./editor");',
      "src/actions.ts": 'export { action } from "./runtime";',
      "src/runtime.ts": 'import "./entry"; export const action = 1;',
      "src/spec.ts": "export type Spec = string;",
      "src/editor.ts": 'import "./runtime";',
    });

    expect(initialModules(source, "src/entry.ts")).toEqual(
      new Set(["src/entry.ts", "src/actions.ts", "src/runtime.ts"]),
    );
  });
});

describe("inspectDependencies", () => {
  it("tracks the authenticated slicer worker as a runtime dependency", () => {
    const from = "src/features/slicing/wasm/client.ts";
    const target = "/api/v1/slicing/browser/runtime/host.0f3228fe296b95e5.js";
    const result = inspect({
      [from]: `new Worker("${target}", { type: "module", credentials: "same-origin" });`,
    });
    expect(result.diagnostics).toEqual([]);
    expect(result.edges).toMatchObject([{ from, target, kind: "worker", typeOnly: false }]);
  });

  it("rejects a worker outside the pinned runtime contract", () => {
    const from = "src/features/slicing/wasm/client.ts";
    const target = "/api/v1/slicing/browser/runtime/host.0f3228fe296b95e5.js";
    for (const [module, source] of [
      [from, `new Worker("${target.replace("0f32", "0f31")}");`],
      [from, `new Worker("${target}?code=other");`],
      [from, `new Worker("https://example.org${target}");`],
      [from, `new SharedWorker("${target}");`],
      ["src/features/slicing/other.ts", `new Worker("${target}");`],
    ]) {
      expect(inspect({ [module]: source }).diagnostics).toMatchObject([{ code: "computed" }]);
    }
  });

  it("exposes the engine settings card without exporting the editor internals", () => {
    const from = "src/components/settings/api-settings.tsx";
    const card = "src/features/slicing/engine-settings.tsx";
    const internal = "src/features/slicing/engine-preference.ts";
    expect(
      edge(from, card, 'import { EngineSettingsCard } from "@/features/slicing/engine-settings";')
        .diagnostics,
    ).toEqual([]);
    expect(
      edge(
        from,
        internal,
        'import { installedEngine } from "@/features/slicing/engine-preference";',
      ).diagnostics,
    ).toMatchObject([{ code: "boundary" }]);
  });

  it("accepts permitted dependency directions", () => {
    const result = inspect({
      "src/pages/setup.tsx": 'import { setupEntryOptions } from "@/features/setup/entry";',
      "src/features/setup/entry.ts": 'import { getSetupStatus } from "@/lib/api/config";',
      "src/lib/api/config.ts": 'import { getJson } from "./request";',
      "src/lib/api/request.ts": 'import { getStoredToken } from "@/lib/auth";',
      "src/lib/auth.ts": 'export { getStoredToken } from "./auth-store";',
      "src/lib/auth-store.ts": "export const getStoredToken = () => null;",
      "src/lib/queries.ts": 'import { options } from "@/features/library/multipart";',
      "src/features/library/multipart.ts": "export const options = {};",
      "packages/ui/src/index.ts": 'import { format } from "@printstash/domain/format";',
      "packages/domain/src/format.ts": "export const format = String;",
    });

    expect(result.diagnostics).toEqual([]);
  });

  it.each([
    "src/features/printers/cameras.ts",
    "src/features/printers/config-workspace.tsx",
    "src/features/printers/settings-edit.ts",
    "src/features/printers/settings-review.tsx",
    "src/features/library/builds.ts",
    "src/features/library/collection-navigation.ts",
    "src/features/library/collection-overview.ts",
  ])("accepts published feature interfaces: %s", (target) => {
    const result = edge(
      "src/components/consumer.tsx",
      target,
      `import { value } from "@/${target.slice(4).replace(/\.tsx?$/, "")}";`,
    );

    expect(result.diagnostics).toEqual([]);
  });

  it.each([
    { label: "relative", specifier: "./leaf", target: "src/leaf.ts" },
    { label: "alias", specifier: "@/leaf", target: "src/leaf.ts" },
    { label: "directory index", specifier: "./leaf", target: "src/leaf/index.ts" },
    { label: "JavaScript extension", specifier: "./leaf.js", target: "src/leaf.ts" },
    { label: "workspace root", specifier: "@printstash/ui", target: "packages/ui/src/index.ts" },
    {
      label: "workspace exact",
      specifier: "@printstash/domain/format",
      target: "packages/domain/src/format.ts",
    },
    {
      label: "workspace wildcard",
      specifier: "@printstash/ui/button",
      target: "packages/ui/src/components/button.tsx",
    },
  ])("resolves first-party module identities: $label", ({ specifier, target }) => {
    const result = inspect({
      "src/entry.ts": `import { value } from "${specifier}";`,
      [target]: "export const value = 1;",
    });

    expect(result.edges).toMatchObject([{ from: "src/entry.ts", target, line: 1 }]);
    expect(result.diagnostics).toEqual([]);
  });

  it.each([
    {
      label: "static",
      source: 'import { value } from "./leaf";',
      kind: "static",
      symbols: ["value"],
    },
    { label: "side effect", source: 'import "./leaf";', kind: "static", symbols: [] },
    {
      label: "named re-export",
      source: 'export { value } from "./leaf";',
      kind: "reexport",
      symbols: ["value"],
    },
    {
      label: "star re-export",
      source: 'export * from "./leaf";',
      kind: "reexport",
      symbols: ["*"],
    },
    {
      label: "dynamic",
      source: 'const load = () => import("./leaf");',
      kind: "dynamic",
      symbols: ["*"],
    },
    { label: "literal template", source: "import(`./leaf`);", kind: "dynamic", symbols: ["*"] },
    {
      label: "require",
      source: 'const value = require("./leaf");',
      kind: "static",
      symbols: ["*"],
    },
    {
      label: "TS require",
      source: 'import value = require("./leaf");',
      kind: "static",
      symbols: ["*"],
    },
    {
      label: "type expression",
      source: 'type T = import("./leaf").Value;',
      kind: "type",
      symbols: ["*"],
    },
  ])("discovers supported import syntax: $label", ({ source, kind, symbols }) => {
    const result = inspect({
      "src/entry.ts": `\n${source}`,
      "src/leaf.ts": "export const value = 1;",
    });

    expect(result.edges).toMatchObject([
      { from: "src/entry.ts", target: "src/leaf.ts", line: 2, kind, symbols },
    ]);
  });

  it.each([
    { label: "type import", source: 'import type { Value } from "./leaf";', typeOnly: true },
    {
      label: "specifier type import",
      source: 'import { type Value } from "./leaf";',
      typeOnly: true,
    },
    {
      label: "mixed import",
      source: 'import { type Value, value } from "./leaf";',
      typeOnly: false,
    },
    { label: "type export", source: 'export type { Value } from "./leaf";', typeOnly: true },
    {
      label: "specifier type export",
      source: 'export { type Value } from "./leaf";',
      typeOnly: true,
    },
    {
      label: "mixed export",
      source: 'export { type Value, value } from "./leaf";',
      typeOnly: false,
    },
    { label: "star type export", source: 'export type * from "./leaf";', typeOnly: true },
    { label: "type expression", source: 'type T = import("./leaf").Value;', typeOnly: true },
  ])("distinguishes explicit type-only edges: $label", ({ source, typeOnly }) => {
    const result = inspect({ "src/entry.ts": source, "src/leaf.ts": "export const value = 1;" });

    expect(result.edges).toMatchObject([{ typeOnly }]);
  });

  it("excludes nonproduction graph roots", () => {
    const result = inspect({
      "src/entry.ts": "export const value = 1;",
      "src/__tests__/entry.test.ts": 'import("missing");',
      "src/entry.spec.ts": 'import("missing");',
      "src/test-support/fixtures.ts": 'import("missing");',
      "src/generated/types.ts": 'import("missing");',
      "src/env.d.ts": 'import("missing");',
      "src/node_modules/dep/index.ts": 'import("missing");',
      "src/artifacts/file.ts": 'import("missing");',
      "packages/ui/dist/index.ts": 'import("missing");',
      "tests/repo/a.test.ts": 'import("missing");',
    });

    expect(result.files).toEqual(["src/entry.ts"]);
    expect(result.edges).toEqual([]);
  });

  it.each([
    {
      label: "package alias",
      from: "packages/ui/src/index.ts",
      target: "src/lib/value.ts",
      specifier: "@/lib/value",
    },
    {
      label: "package relative",
      from: "packages/ui/src/index.ts",
      target: "src/lib/value.ts",
      specifier: "../../../src/lib/value",
    },
    {
      label: "type-only package",
      from: "packages/domain/src/index.ts",
      target: "src/types/value.ts",
      specifier: "@/types/value",
    },
    {
      label: "domain UI",
      from: "packages/domain/src/index.ts",
      target: "packages/ui/src/index.ts",
      specifier: "@printstash/ui",
    },
    {
      label: "workspace private relative",
      from: "src/entry.ts",
      target: "packages/ui/src/lib/private.ts",
      specifier: "../packages/ui/src/lib/private",
    },
  ])("rejects package boundary bypasses: $label", ({ from, target, specifier }) => {
    const result = edge(from, target, `import type { Value } from "${specifier}";`);

    expect(result.diagnostics).toMatchObject([{ code: "boundary", from, line: 1 }]);
  });

  it("rejects undeclared workspace entry points", () => {
    const result = inspect({
      "src/entry.ts": 'import { value } from "@printstash/domain/private";',
      "packages/domain/src/private.ts": "export const value = 1;",
    });

    expect(result.diagnostics).toEqual([
      {
        code: "unresolved",
        from: "src/entry.ts",
        line: 1,
        message: "Cannot resolve @printstash/domain/private",
      },
    ]);
  });

  it.each([
    { label: "React", from: "src/lib/api/request.ts", target: "react", specifier: "react" },
    {
      label: "Query",
      from: "src/lib/api/models.ts",
      target: "@tanstack/react-query",
      specifier: "@tanstack/react-query",
    },
    {
      label: "components",
      from: "src/lib/api/models.ts",
      target: "src/components/card.tsx",
      specifier: "@/components/card",
    },
    {
      label: "routes",
      from: "src/lib/api/models.ts",
      target: "src/pages/setup.tsx",
      specifier: "@/pages/setup",
    },
    {
      label: "features",
      from: "src/lib/api/models.ts",
      target: "src/features/setup/entry.ts",
      specifier: "@/features/setup/entry",
    },
    {
      label: "authenticated guide",
      from: "src/lib/api/config.ts",
      target: "src/features/setup/guide.ts",
      specifier: "@/features/setup/guide",
    },
    {
      label: "transport to endpoint",
      from: "src/lib/api/request.ts",
      target: "src/lib/api/models.ts",
      specifier: "@/lib/api/models",
    },
  ])("rejects upward transport dependencies: $label", ({ from, target, specifier }) => {
    const result = edge(from, target, `export * from "${specifier}";`);

    expect(result.diagnostics).toMatchObject([{ code: "boundary", from, line: 1 }]);
  });

  it.each(["session-transport", "auth-store", "events"])(
    "rejects infrastructure feature dependencies: %s",
    (name) => {
      const result = edge(
        `src/lib/${name}.ts`,
        "src/features/setup/entry.ts",
        'import("@/features/setup/entry");',
      );

      expect(result.diagnostics).toMatchObject([{ code: "boundary", from: `src/lib/${name}.ts` }]);
    },
  );

  it.each(["src/pages/setup.tsx", "src/features/auth/entry.ts"])(
    "rejects private feature consumption: %s",
    (from) => {
      const result = edge(
        from,
        "src/features/setup/private.ts",
        'import type { Value } from "@/features/setup/private";',
      );

      expect(result.diagnostics).toMatchObject([
        {
          code: "boundary",
          message: "Feature internals are private: src/features/setup/private.ts",
        },
      ]);
    },
  );

  it.each(["src/pages/setup.tsx", "src/main.tsx", "src/router.tsx"])(
    "rejects feature route composition dependencies: %s",
    (target) => {
      const result = edge("src/features/setup/entry.ts", target, `import("@/${target.slice(4)}");`);

      expect(result.diagnostics).toMatchObject([
        { code: "boundary", from: "src/features/setup/entry.ts" },
      ]);
    },
  );

  it("rejects upward shared-contract dependencies", () => {
    const result = edge(
      "src/types/config.ts",
      "src/lib/api/config.ts",
      'export type { Value } from "@/lib/api/config";',
    );

    expect(result.diagnostics).toMatchObject([{ code: "boundary", from: "src/types/config.ts" }]);
  });

  it.each<{
    label: string;
    files: Record<string, string>;
    members: string[];
    connections: [string, string][];
  }>([
    {
      label: "static",
      files: { "src/a.ts": 'import "./b";', "src/b.ts": 'import "./a";' },
      members: ["src/a.ts", "src/b.ts"],
      connections: [
        ["src/a.ts", "src/b.ts"],
        ["src/b.ts", "src/a.ts"],
      ],
    },
    {
      label: "lazy",
      files: { "src/a.ts": 'import("./b");', "src/b.ts": 'import "./a";' },
      members: ["src/a.ts", "src/b.ts"],
      connections: [
        ["src/a.ts", "src/b.ts"],
        ["src/b.ts", "src/a.ts"],
      ],
    },
    {
      label: "self",
      files: { "src/a.ts": 'import "./a";', "src/b.ts": "" },
      members: ["src/a.ts"],
      connections: [["src/a.ts", "src/a.ts"]],
    },
    {
      label: "internal edges in source order",
      files: {
        "src/a.ts": 'import "./b"; import "./outside"; import "./a"; import("./b");',
        "src/b.ts": 'import "./a";',
        "src/outside.ts": "",
      },
      members: ["src/a.ts", "src/b.ts"],
      connections: [
        ["src/a.ts", "src/b.ts"],
        ["src/a.ts", "src/a.ts"],
        ["src/a.ts", "src/b.ts"],
        ["src/b.ts", "src/a.ts"],
      ],
    },
  ])("reports runtime strongly connected components: $label", ({ files, members, connections }) => {
    const result = inspect(files);

    expect(result.runtimeCycles.map((group) => group.members)).toEqual([members]);
    expect(result.runtimeCycles[0].edges.map((item) => [item.from, item.target])).toEqual(
      connections,
    );
    expect(result.diagnostics).toMatchObject([{ code: "runtime-cycle" }]);
  });

  it("reports cycles involving type-only edges", () => {
    const result = inspect({
      "src/a.ts": 'import type { Value } from "./b";',
      "src/b.ts": 'import "./a";',
    });

    expect(result.runtimeCycles).toEqual([]);
    expect(result.allCycles.map((group) => group.members)).toEqual([["src/a.ts", "src/b.ts"]]);
    expect(result.diagnostics).toMatchObject([{ code: "type-cycle" }]);
  });

  it.each([
    {
      label: "dynamic",
      source: 'const name = "./b"; import(name);',
      message: "Review unresolved dynamic import: name",
    },
    {
      label: "worker module",
      source: "new Worker(new URL(name, import.meta.url));",
      message: "Review unresolved worker import: name",
    },
    {
      label: "worker base",
      source: 'new Worker(new URL("./worker.ts", location.href));',
      message: "Review worker URL that is not relative to import.meta.url",
    },
    {
      label: "direct worker",
      source: "new Worker(name);",
      message: "Review worker URL that is not relative to import.meta.url",
    },
  ])("reports unresolved computed imports: $label", ({ source, message }) => {
    const result = inspect({ "src/a.ts": `\n${source}` });

    expect(result.diagnostics).toEqual([{ code: "computed", from: "src/a.ts", line: 2, message }]);
  });

  it.each([
    'import.meta.glob<MessageCatalog>("./*.json", { import: "default" })',
    'import.meta.glob(["./*.svg", `./images/*.png`], { eager: true })',
  ])("allows resource globs: %s", (source) => {
    const result = inspect({ "src/locales/registry.ts": source });

    expect(result.edges).toEqual([]);
    expect(result.diagnostics).toEqual([]);
  });

  it("ignores glob on an ordinary meta object", () => {
    const result = inspect({
      "src/a.ts": 'function load(meta: Loader) { return meta.glob("./features/books/*.ts"); }',
    });

    expect(result.diagnostics).toEqual([]);
  });

  it.each([
    'import.meta.glob("./features/books/*.ts")',
    'import.meta.glob<Book>("./**/*.tsx", { eager: true })',
    'import.meta.glob(["./*.json", "./*.js"])',
    'import.meta.glob(["./*.json", ...patterns])',
    'import.meta.glob("./**/*")',
    'import.meta.glob("./*.{ts,json}")',
    "import.meta.glob(pattern)",
    "import.meta.glob(`./${name}/*.json`)",
    "import.meta.glob([])",
    "import.meta.glob()",
  ])("requires explicit modules for unverified globs: %s", (source) => {
    const result = edge("src/a.ts", "src/features/books/private.ts", `\n${source}`);

    expect(result.edges).toEqual([]);
    expect(result.diagnostics).toEqual([
      {
        code: "computed",
        from: "src/a.ts",
        line: 2,
        message: "Cannot verify import.meta.glob dependencies. Import modules explicitly.",
      },
    ]);
  });

  it.each(["./missing", "@/missing"])("rejects unresolved first-party imports: %s", (specifier) => {
    const result = inspect({ "src/a.ts": `import "${specifier}";` });

    expect(result.diagnostics).toEqual([
      { code: "unresolved", from: "src/a.ts", line: 1, message: `Cannot resolve ${specifier}` },
    ]);
  });

  it("rejects parser failures", () => {
    const result = inspect({ "src/a.ts": "const = ;" });

    expect(result.diagnostics).toMatchObject([{ code: "parse", from: "src/a.ts", line: 1 }]);
  });

  const legacyFixture = [
    {
      from: "src/lib/api/request.ts",
      target: "src/lib/query-client.ts",
      symbols: ["queryClient", "invalidateQueriesForPath"],
      reason: "Synthetic exception engine fixture",
      removeBy: "M10 fixture",
    },
  ];
  it("prohibits transport Query imports without migration exceptions", () => {
    expect(MIGRATION_EXCEPTIONS).toEqual([]);
    const result = inspectDependencies(
      project({
        "src/lib/api/request.ts": 'import { queryClient } from "@/lib/query-client";',
        "src/lib/query-client.ts": "export const queryClient = {};",
      }),
      MIGRATION_EXCEPTIONS,
    );
    expect(result.diagnostics.map((item) => item.code)).toEqual(["boundary"]);
  });
  it.each([
    {
      label: "exact",
      source: 'import { queryClient, invalidateQueriesForPath } from "@/lib/query-client";',
      expected: [],
    },
    {
      label: "renamed local bindings",
      source:
        'import { queryClient as cache, invalidateQueriesForPath as invalidate } from "@/lib/query-client";',
      expected: [],
    },
    {
      label: "extra symbol",
      source:
        'import { queryClient, invalidateQueriesForPath, queryKeys } from "@/lib/query-client";',
      expected: ["boundary", "stale-exception"],
    },
    {
      label: "namespace",
      source: 'import * as client from "@/lib/query-client";',
      expected: ["boundary", "stale-exception"],
    },
    {
      label: "changed target",
      source: 'import { queryClient, invalidateQueriesForPath } from "@/lib/queries";',
      expected: ["boundary", "stale-exception"],
    },
    {
      label: "type-only substitution",
      source: 'import type { queryClient, invalidateQueriesForPath } from "@/lib/query-client";',
      expected: ["boundary", "stale-exception"],
    },
  ])("limits an exception to its declared edge: $label", ({ source, expected }) => {
    const result = inspectDependencies(
      project({
        "src/lib/api/request.ts": source,
        "src/lib/query-client.ts": "export const queryClient = {};",
        "src/lib/queries.ts": "export const queryClient = {};",
      }),
      legacyFixture,
    );

    expect(result.diagnostics.map((item) => item.code)).toEqual(expected);
  });

  it("rejects stale exceptions", () => {
    const result = inspectDependencies(
      project({ "src/lib/api/request.ts": "export const value = 1;" }),
      legacyFixture,
    );

    expect(result.diagnostics).toMatchObject([
      {
        code: "stale-exception",
        from: "src/lib/api/request.ts",
        message: expect.stringContaining("M10"),
      },
    ]);
  });

  it.each(["Worker", "SharedWorker"])("discovers literal worker module loads: %s", (worker) => {
    const result = inspect({
      "src/a.ts": `new ${worker}(new URL("./worker.ts", import.meta.url), { type: "module" });`,
      "src/worker.ts": "export const value = 1;",
    });

    expect(result.edges).toEqual([
      {
        from: "src/a.ts",
        target: "src/worker.ts",
        specifier: "./worker.ts",
        kind: "worker",
        typeOnly: false,
        line: 1,
        symbols: ["*"],
      },
    ]);
    expect(result.diagnostics).toEqual([]);
  });

  it.each(["src/test-support/factory.ts", "src/lib/__tests__/fixture.ts", "src/lib/value.test.ts"])(
    "rejects production test dependencies: %s",
    (target) => {
      const result = edge("src/entry.ts", target, `import "@/${target.slice(4)}";`);

      expect(result.diagnostics).toMatchObject([
        {
          code: "boundary",
          from: "src/entry.ts",
          message: `Production cannot import test or fixture modules: ${target}`,
        },
      ]);
    },
  );

  describe("domain independence from UI frameworks", () => {
    const domainFile = "packages/domain/src/rules.ts";
    const uiDiagnostic = (target: string, line = 1, from = domainFile) => ({
      code: "boundary",
      from,
      line,
      message: `Domain cannot depend on UI frameworks: ${target}`,
    });

    it.each([
      { specifier: "react", symbol: "useMemo" },
      { specifier: "react-dom", symbol: "createPortal" },
      { specifier: "react-router-dom", symbol: "Link" },
      { specifier: "@tanstack/react-query", symbol: "useQuery" },
      { specifier: "@tanstack/react-query-devtools", symbol: "ReactQueryDevtools" },
      { specifier: "@tanstack/react-router", symbol: "useRouter" },
      { specifier: "@tanstack/react-virtual", symbol: "useVirtualizer" },
      { specifier: "three", symbol: "Vector3" },
      { specifier: "three-stdlib", symbol: "STLLoader" },
      { specifier: "@react-three/fiber", symbol: "Canvas" },
      { specifier: "@react-three/drei", symbol: "OrbitControls" },
      { specifier: "@xyflow/react", symbol: "ReactFlow" },
      { specifier: "@dnd-kit/core", symbol: "DndContext" },
      { specifier: "@radix-ui/react-slot", symbol: "Slot" },
      { specifier: "lucide-react", symbol: "Box" },
      { specifier: "react-markdown", symbol: "default as Markdown" },
      { specifier: "react-pdf", symbol: "Document" },
      { specifier: "recharts", symbol: "LineChart" },
      { specifier: "sonner", symbol: "toast" },
    ])("rejects direct domain imports of $specifier", ({ specifier, symbol }) => {
      const result = inspect({ [domainFile]: `\nimport { ${symbol} } from "${specifier}";` });

      expect(result.diagnostics).toEqual([uiDiagnostic(specifier, 2)]);
    });

    it.each([
      "react/jsx-runtime",
      "react-dom/client",
      "three/examples/jsm/loaders/STLLoader.js",
      "three/addons/controls/OrbitControls.js",
      "@react-three/fiber/native",
      "@tanstack/react-router/ssr",
    ])("rejects domain imports of UI framework subpaths: %s", (specifier) => {
      const result = inspect({ [domainFile]: `import "${specifier}";` });

      expect(result.diagnostics).toEqual([uiDiagnostic(specifier)]);
    });

    it.each([
      { label: "named re-export", source: 'export { Canvas } from "@react-three/fiber";' },
      { label: "star re-export", source: 'export * from "@tanstack/react-router";' },
      { label: "dynamic import", source: 'const load = () => import("three");' },
      { label: "require", source: 'const fiber = require("@react-three/fiber");' },
    ])("rejects domain UI framework dependencies through $label", ({ source }) => {
      const result = inspect({ [domainFile]: source });

      expect(result.diagnostics).toMatchObject([{ code: "boundary", from: domainFile, line: 1 }]);
    });

    it.each([
      { label: "type import", source: 'import type { Vector3 } from "three";' },
      {
        label: "specifier type import",
        source: 'import { type Router } from "@tanstack/react-router";',
      },
      { label: "type re-export", source: 'export type { CanvasProps } from "@react-three/fiber";' },
      {
        label: "type expression",
        source: 'type Item = import("@tanstack/react-virtual").VirtualItem;',
      },
    ])("rejects type-only domain UI framework dependencies: $label", ({ source }) => {
      const result = inspect({ [domainFile]: source });

      expect(result.edges).toMatchObject([{ typeOnly: true }]);
      expect(result.diagnostics).toMatchObject([{ code: "boundary", from: domainFile, line: 1 }]);
    });

    it("reports the domain module that declares the UI framework dependency", () => {
      const result = inspect({
        "packages/domain/src/index.ts": 'export { scene } from "./scene";',
        "packages/domain/src/scene.ts":
          'import { describe } from "./format";\n\nimport { Canvas } from "@react-three/fiber";\nexport const scene = Canvas;',
        "packages/domain/src/format.ts": "export const describe = String;",
      });

      expect(result.diagnostics).toEqual([
        uiDiagnostic("@react-three/fiber", 3, "packages/domain/src/scene.ts"),
      ]);
    });

    it.each([
      "reactive-store",
      "three-way-merge",
      "@tanstack/query-core",
      "@tanstack/react-routes",
    ])("accepts domain packages that only share a UI framework prefix: %s", (specifier) => {
      const result = inspect({ [domainFile]: `import { value } from "${specifier}";` });

      expect(result.edges).toMatchObject([{ target: specifier }]);
      expect(result.diagnostics).toEqual([]);
    });

    it("accepts pure domain formatting with an explicit locale", () => {
      const result = inspect({
        "packages/domain/src/format.ts":
          'export const formatGrams = (grams: number, locale: string) =>\n  new Intl.NumberFormat(locale, { style: "unit", unit: "gram" }).format(grams);',
        "packages/domain/src/index.ts": 'export { formatGrams } from "./format";',
      });

      expect(result.edges).toMatchObject([{ target: "packages/domain/src/format.ts" }]);
      expect(result.diagnostics).toEqual([]);
    });

    it.each([
      { from: "src/components/spool-scene.tsx", label: "app component" },
      { from: "packages/ui/src/components/spool-scene.tsx", label: "UI package" },
    ])("accepts UI framework consumers of domain formatting: $label", ({ from }) => {
      const result = inspect({
        [from]: [
          'import { useMemo } from "react";',
          'import { useRouter } from "@tanstack/react-router";',
          'import { useVirtualizer } from "@tanstack/react-virtual";',
          'import { Vector3 } from "three";',
          'import { Canvas } from "@react-three/fiber";',
          'import { format } from "@printstash/domain/format";',
        ].join("\n"),
        "packages/domain/src/format.ts": "export const format = String;",
      });

      expect(result.edges).toHaveLength(6);
      expect(result.diagnostics).toEqual([]);
    });

    it("leaves nonproduction domain files outside the production graph", () => {
      const result = inspect({
        [domainFile]: "export const value = 1;",
        "packages/domain/src/__tests__/rules.test.ts":
          'import { render } from "@testing-library/react";',
        "packages/domain/src/rules.spec.ts": 'import { useMemo } from "react";',
        "packages/domain/vitest.config.ts": 'import react from "@vitejs/plugin-react";',
      });

      expect(result.files).toEqual([domainFile]);
      expect(result.diagnostics).toEqual([]);
    });

    it("fails closed on computed domain imports", () => {
      const result = inspect({ [domainFile]: 'const name = "three";\nimport(name);' });

      expect(result.diagnostics).toEqual([
        {
          code: "computed",
          from: domainFile,
          line: 2,
          message: "Review unresolved dynamic import: name",
        },
      ]);
    });

    it.each([
      {
        label: "implicit JSX runtime",
        file: "packages/domain/src/badge.tsx",
        source: "export const badge = <span />;",
      },
      {
        label: "triple-slash type reference",
        file: domainFile,
        source: '/// <reference types="three" />\nexport const value = 1;',
      },
    ])("leaves non-import UI dependencies outside the import graph: $label", ({ file, source }) => {
      const result = inspect({ [file]: source });

      expect(result.edges).toEqual([]);
      expect(result.diagnostics).toEqual([]);
    });
  });

  describe("worker realm isolation", () => {
    const client = "src/lib/parser-client.ts";
    const worker = "src/lib/parser-worker.ts";
    const spawn = `new Worker(new URL("./parser-worker.ts", import.meta.url), { type: "module" });`;
    const workerDiagnostic = (from: string, line: number, path: string[]) => ({
      code: "boundary",
      from,
      line,
      message: `Workers cannot load React or DOM modules: ${path.join(" -> ")}`,
    });

    it.each<{ label: string; specifier: string; target: string; files: Record<string, string> }>([
      { label: "React package", specifier: "react", target: "react", files: {} },
      {
        label: "React component",
        specifier: "@/components/toolpath-legend",
        target: "src/components/toolpath-legend.tsx",
        files: { "src/components/toolpath-legend.tsx": "export const Legend = () => <ol />;" },
      },
      {
        label: "DOM theme reader",
        specifier: "./theme-tokens",
        target: "src/lib/theme-tokens.ts",
        files: { "src/lib/theme-tokens.ts": "export const readHeightRamp = () => [];" },
      },
    ])("rejects a worker that imports a $label", ({ specifier, target, files }) => {
      const result = inspect({
        [client]: spawn,
        [worker]: `\nimport { value } from "${specifier}";`,
        ...files,
      });

      expect(result.diagnostics).toEqual([workerDiagnostic(worker, 2, [worker, target])]);
    });

    it("reports the import path when a shared module reaches the DOM theme reader", () => {
      const result = inspect({
        [client]: spawn,
        [worker]: 'import { parse } from "./toolpath";',
        "src/lib/toolpath.ts":
          'import { arc } from "./arcs";\nimport { readHeightRamp } from "./theme-tokens";\nexport const parse = arc;',
        "src/lib/arcs.ts": "export const arc = 1;",
        "src/lib/theme-tokens.ts":
          'import { useMemo } from "react";\nexport const readHeightRamp = useMemo;',
      });

      expect(result.diagnostics).toEqual([
        workerDiagnostic("src/lib/toolpath.ts", 2, [
          worker,
          "src/lib/toolpath.ts",
          "src/lib/theme-tokens.ts",
        ]),
      ]);
    });

    it.each([
      { label: "re-export", source: 'export { Legend } from "./legend";' },
      { label: "dynamic import", source: 'const load = () => import("./legend");' },
      { label: "require", source: 'const legend = require("./legend");' },
    ])("rejects a worker that loads a component through $label", ({ source }) => {
      const result = inspect({
        [client]: spawn,
        [worker]: source,
        "src/lib/legend.tsx": "export const Legend = () => <ol />;",
      });

      expect(result.diagnostics).toEqual([
        workerDiagnostic(worker, 1, [worker, "src/lib/legend.tsx"]),
      ]);
    });

    it("accepts a client that posts the DOM preference to its worker as data", () => {
      const result = inspect({
        [client]: [
          'import { readHeightRamp } from "./theme-tokens";',
          'import { Legend } from "@/components/toolpath-legend";',
          `const parser = ${spawn}`,
          "parser.postMessage({ heightRamp: readHeightRamp() });",
        ].join("\n"),
        [worker]: [
          'import { parse, type HeightRamp } from "./toolpath";',
          'import type { Reply } from "./parser-protocol";',
          'import type { LegendProps } from "@/components/toolpath-legend";',
          'type Ramp = import("./theme-tokens").Ramp;',
          "export const run = (ramp: HeightRamp): Reply => parse(ramp);",
        ].join("\n"),
        "src/lib/toolpath.ts": 'import { arc } from "./arcs";\nexport const parse = arc;',
        "src/lib/arcs.ts": "export const arc = 1;",
        "src/lib/parser-protocol.ts":
          'import type { Data } from "./toolpath";\nexport type Reply = Data;',
        "src/lib/theme-tokens.ts":
          'import { useMemo } from "react";\nexport const readHeightRamp = useMemo;',
        "src/components/toolpath-legend.tsx": "export const Legend = () => <ol />;",
      });

      expect(result.diagnostics).toEqual([]);
    });

    it("accepts worker geometry loaders that need no document", () => {
      const result = inspect({
        "src/lib/mesh-client.ts":
          'new Worker(new URL("../workers/mesh.worker.ts", import.meta.url), { type: "module" });',
        "src/workers/mesh.worker.ts": [
          'import { MeshoptDecoder } from "meshoptimizer/decoder";',
          'import { decode } from "@/lib/mesh-format";',
          'const load = () => import("three/addons/loaders/STLLoader.js");',
        ].join("\n"),
        "src/lib/mesh-format.ts": 'import type { Vector3 } from "three";\nexport const decode = 1;',
      });

      expect(result.edges).toHaveLength(5);
      expect(result.diagnostics).toEqual([]);
    });

    it("selects the import-free worker for global checks", () => {
      const result = inspect({
        [client]: spawn,
        [worker]: "export const ramp = getComputedStyle(window.document.documentElement);",
      });

      expect(result.workerFiles).toEqual(new Set([worker]));
    });

    it("selects only runtime dependencies for worker global checks", () => {
      const result = inspect({
        [client]: `document.title; ${spawn}`,
        [worker]: 'import "./parser"; import type { Reply } from "./protocol";',
        "src/lib/parser.ts": 'export { title } from "./helper";',
        "src/lib/helper.ts": "export const title = document.title;",
        "src/lib/protocol.ts": "export type Reply = string; window.close();",
      });

      expect(result.workerFiles).toEqual(
        new Set([worker, "src/lib/parser.ts", "src/lib/helper.ts"]),
      );
    });
  });

  const production = readDependencyProject(resolve(__dirname, "../.."));
  const result = inspectDependencies(production);

  it("enforces the production repository graph", () => {
    expect(result.diagnostics).toEqual([]);
  });

  new RuleTester().run("worker-globals", workerGlobals, {
    valid: [
      ...Array.from(result.workerFiles, (filename) => ({
        name: filename,
        filename,
        code: production.files.get(filename)!,
      })),
      ...[
        "type Doc = typeof document; type Win = typeof window;",
        "function render(window: string) { const document = window; return { document }; }",
        "const options = { window: 2 }; options.window;",
        "if (typeof window !== 'undefined') window.close();",
        "if (typeof window === 'object') document.title;",
        "function title() { if (typeof document === 'undefined') { return; } return document.title; }",
        '"undefined" !== typeof document && document.title;',
        'if (typeof globalThis.document !== "undefined") globalThis.document.title;',
        "function local(globalThis: {document: string}) { return globalThis.document; }",
        "typeof document === 'undefined' || document.title;",
        "typeof document === 'undefined' ? null : document.title;",
        "typeof window !== 'undefined' && window.location;",
        "function title() { if (typeof document === 'undefined') return; return document.title; }",
      ].map((code) => ({ filename: "portable.ts", code })),
    ],
    invalid: [
      {
        filename: "worker.ts",
        code: "export const ramp = getComputedStyle(window.document.documentElement);",
        name: "window",
      },
      { filename: "helper.ts", code: "export const title = document.title;", name: "document" },
      {
        filename: "scope.ts",
        code: "function f(window: string) { return window; } window.close();",
        name: "window",
      },
      {
        filename: "hoisted.ts",
        code: 'function run(){ read(); if(typeof window==="undefined") return; function read(){ document.title; } }',
        name: "document",
      },
      { filename: "global.ts", code: "globalThis.document.title;", name: "document" },
      { filename: "computed.ts", code: 'globalThis["window"].close();', name: "window" },
      {
        filename: "local-guard.ts",
        code: "function f(window: string) { if (typeof window !== 'undefined') document.title; }",
        name: "document",
      },
      {
        filename: "guard.ts",
        code: "if (typeof document === 'undefined') document.title;",
        name: "document",
      },
    ].map(({ filename, code, name }) => ({
      filename,
      code,
      errors: [{ message: `Workers cannot read ${name}`, line: 1 }],
    })),
  });
});

describe("readDependencyProject", () => {
  afterEach(() => {
    for (const root of workspaceRoots.splice(0)) rmSync(root, { recursive: true, force: true });
  });

  it("rejects undisclosed workspace packages", () => {
    const root = workspaceFixture(["ui", "domain", "new-package"], 'packages:\n  - "packages/*"\n');

    expect(() => readDependencyProject(root)).toThrow(
      "Workspace package roots changed: domain,new-package,ui; update the dependency boundary policy",
    );
  });

  it("rejects changed workspace source patterns", () => {
    const root = workspaceFixture(["ui", "domain"], 'packages:\n  - "packages/*"\n  - "other/*"\n');

    expect(() => readDependencyProject(root)).toThrow(
      "Workspace patterns changed; update the dependency boundary source roots",
    );
  });
});

// The import graph cannot see globals. Exercise the production compiler settings
// separately from the tests' Vite, Vitest and DOM ambient declarations.
describe("domain without browser globals", () => {
  const frontend = resolve(__dirname, "../..");

  function checkDomain(source: string) {
    const root = mkdtempSync(join(tmpdir(), "printstash-domain-"));
    try {
      mkdirSync(join(root, "packages/domain/src/nested"), { recursive: true });
      mkdirSync(join(root, "scripts"));
      mkdirSync(join(root, "src/lib"), { recursive: true });
      for (const file of [
        "tsconfig.json",
        "packages/domain/tsconfig.json",
        "scripts/tsconfig.domain.json",
      ]) {
        copyFileSync(join(frontend, file), join(root, file));
      }
      writeFileSync(
        join(root, "src/lib/adapter.ts"),
        'localStorage.setItem("key", document.title);',
      );
      writeFileSync(join(root, "packages/domain/src/nested/rule.ts"), source);
      return spawnSync(
        process.execPath,
        [
          join(frontend, "node_modules/typescript/bin/tsc"),
          "-p",
          "scripts/tsconfig.domain.json",
          "--pretty",
          "false",
        ],
        { cwd: root, encoding: "utf8" },
      );
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  }

  it.each([
    "window.localStorage.getItem('key')",
    "document.title = 'title'",
    "localStorage.setItem('key', 'value')",
    "globalThis.window.localStorage.clear()",
    "globalThis.document.title",
    "globalThis.localStorage.setItem('key', 'value')",
    "globalThis['localStorage'].getItem('key')",
    "const { document } = globalThis",
  ])("rejects direct browser access through %s", (source) => {
    const result = checkDomain(source);
    expect(result.status).not.toBe(0);
    expect(result.stdout).toContain("packages/domain/src/nested/rule.ts(1,");
  });

  it("accepts injected names alongside browser access in an app adapter", () => {
    const result = checkDomain(`
      export function format(window: number, document: string, localStorage: { locale: string }) {
        return document + new Intl.NumberFormat(localStorage.locale).format(window);
      }
    `);
    expect(result).toMatchObject({ status: 0, stdout: "", stderr: "" });
  });

  it("decodes saved choices from the real domain exports in Node without web storage", () => {
    const output = execFileSync(
      process.execPath,
      [
        "--no-experimental-webstorage",
        "--input-type=module",
        "-e",
        `
          import { parseCardMetrics } from "@printstash/domain/card-metrics";
          import { parseMetadataPreferences } from "@printstash/domain/metadata-preferences";
          console.log(JSON.stringify({
            browserGlobals: ["window", "document", "localStorage"].filter(name => name in globalThis),
            metrics: parseCardMetrics('["material","slicer","file_count"]'),
            walls: parseMetadataPreferences('{"walls":false}').walls,
          }));
        `,
      ],
      { cwd: frontend, encoding: "utf8" },
    );

    expect(JSON.parse(output)).toEqual({
      browserGlobals: [],
      metrics: ["material", "slicer", "file_count"],
      walls: false,
    });
  });
});
