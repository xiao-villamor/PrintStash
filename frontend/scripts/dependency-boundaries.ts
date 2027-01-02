import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join, posix } from "node:path";
import { defineRule, type ESTree } from "@oxlint/plugins";
import { parseSync, Visitor, type Argument, type Expression } from "oxc-parser";

/** Paths are frontend-relative, including resolved workspace exports. */
export interface WorkspacePackage {
  name: string;
  directory: string;
  exports: Record<string, string>;
}
export interface DependencyProject {
  files: ReadonlyMap<string, string>;
  aliases: Record<string, string[]>;
  packages: readonly WorkspacePackage[];
}
export interface DependencyEdge {
  from: string;
  line: number;
  specifier: string;
  target: string;
  kind: "static" | "reexport" | "dynamic" | "type" | "worker";
  typeOnly: boolean;
  symbols: string[];
}
export interface DependencyDiagnostic {
  code:
    | "parse"
    | "unresolved"
    | "computed"
    | "boundary"
    | "runtime-cycle"
    | "type-cycle"
    | "stale-exception";
  from: string;
  line: number;
  message: string;
}
export interface MigrationException {
  from: string;
  target: string;
  symbols: readonly string[];
  reason: string;
  removeBy: string;
}
export const MIGRATION_EXCEPTIONS: readonly MigrationException[] = [];

/** Existing public modules, not a blanket exemption for future feature internals. */
export const FEATURE_PUBLIC_MODULES = new Set([
  "src/features/auth/entry.ts",
  "src/features/auth/return-destination.ts",
  "src/features/workshop-home/entry.ts",
  "src/features/workshop-home/guides.tsx",
  "src/features/workshop-home/home-dashboard.tsx",
  "src/features/workshop-home/library-navigation.ts",
  "src/features/workshop-home/panel.tsx",
  "src/features/workshop-home/reads.ts",
  "src/features/workshop-home/startup-setting.tsx",
  "src/features/workshop-home/use-home-editor.ts",
  "src/features/setup/entry.ts",
  "src/features/setup/guide.ts",
  "src/features/slicing/engine-settings.tsx",
  "src/features/slicing/entry.ts",
  "src/features/slicing/workspace.tsx",
  "src/features/work/queries.ts",
  "src/features/printers/artifact-identity.ts",
  "src/features/printers/camera-catalog.ts",
  "src/features/printers/cameras.ts",
  "src/features/printers/care/index.ts",
  "src/features/printers/config-workspace.tsx",
  "src/features/printers/controls.ts",
  "src/features/printers/cost-workspace.tsx",
  "src/features/printers/budget.ts",
  "src/features/printers/discovery/index.ts",
  "src/features/printers/bambu/index.ts",
  "src/features/printers/bambu/starts-on-its-screen.ts",
  "src/features/printers/bed/index.ts",
  "src/features/printers/bed/screen.tsx",
  "src/features/printers/bambu/use-start-options.tsx",
  "src/features/printers/objects/index.ts",
  "src/features/printers/observed/index.ts",
  "src/features/printers/observed/text.ts",
  "src/features/printers/observed/diagnosis/index.ts",
  "src/features/printers/octoprint-key/index.ts",
  "src/features/printers/energy/index.ts",
  "src/features/printers/attempts/index.tsx",
  "src/features/printers/outcomes/index.ts",
  "src/features/printers/dispatch-grant/index.ts",
  "src/features/printers/failure-alerts/index.ts",
  "src/features/printers/compatibility-confirmation.ts",
  "src/features/printers/inspection.ts",
  "src/features/printers/queries.ts",
  "src/features/printers/loaded-filament.ts",
  "src/features/printers/materials.ts",
  "src/features/printers/saved-revision.ts",
  "src/features/printers/suggested-printer.ts",
  "src/features/printers/settings-edit.ts",
  "src/features/printers/settings-review.tsx",
  "src/features/printers/print-error.ts",
  "src/features/printers/routing-hold.ts",
  "src/features/printers/slot-banks.ts",
  "src/features/printers/spool-plan.ts",
  "src/features/printers/start-field.tsx",
  "src/features/printers/start-schedule.ts",
  "src/features/printers/spool-display.ts",
  "src/features/printers/spool-fill-meter.tsx",
  "src/features/printers/spool-mark.tsx",
  "src/features/printers/spool-reservations.ts",
  "src/features/printers/state-segments.tsx",
  "src/features/printers/state-timeline.ts",
  "src/features/printers/telemetry.ts",
  ...[
    "authority",
    "batch-edits",
    "browse",
    "card-detail",
    "card-revisions",
    "builds",
    "collection-navigation",
    "collection-overview",
    "design-graph",
    "design-versions",
    "filter-sections",
    "filters",
    "matching-items",
    "model-detail",
    "model-previews",
    "moves",
    "editing",
    "multipart",
    "printable",
    "printable-text",
    "multipart-export",
    "provenance",
    "publish-design-version",
    "mutations",
    "navigation-state",
    "navigation-reads",
    "reading-position",
    "ready-filter",
    "saved-view-choice",
    "saved-views",
    "source-archives",
    "thumbnails",
    "taxonomy",
    "url",
    "version-files",
  ].map((name) => `src/features/library/${name}.ts`),
  "src/features/library/navigation.tsx",
]);
/**
 * Domain code must stay independent of these UI libraries even if an app
 * removes or reinstalls one. The restriction applies
 * at runtime or for types. Matched by package name, so a subpath belongs to its
 * package and a lookalike name sharing a prefix does not.
 */
const UI_FRAMEWORK_PACKAGES: ReadonlySet<string> = new Set([
  "react",
  "react-dom",
  "react-router-dom",
  "@tanstack/react-query",
  "@tanstack/react-query-devtools",
  "@tanstack/react-router",
  "@tanstack/react-virtual",
  "three",
  "three-stdlib",
  "@react-three/fiber",
  "@react-three/drei",
  "@xyflow/react",
  "@dnd-kit/core",
  "@radix-ui/react-slot",
  "lucide-react",
  "react-markdown",
  "react-pdf",
  "recharts",
  "sonner",
]);

const WORKER_INCOMPATIBLE_PACKAGES: ReadonlySet<string> = new Set(
  [...UI_FRAMEWORK_PACKAGES].filter((name) => name !== "three" && name !== "three-stdlib"),
);
const MAIN_THREAD_MODULES: ReadonlySet<string> = new Set(["src/lib/theme-tokens.ts"]);
function mainThreadOnly(target: string): boolean {
  return (
    MAIN_THREAD_MODULES.has(target) ||
    target.endsWith(".tsx") ||
    WORKER_INCOMPATIBLE_PACKAGES.has(packageName(target))
  );
}

function packageName(specifier: string): string {
  const parts = specifier.split("/");
  return (specifier.startsWith("@") ? parts.slice(0, 2) : parts.slice(0, 1)).join("/");
}

const ROOTS = ["src", "packages/ui/src", "packages/domain/src"];
const EXCLUDED = new Set([
  "__tests__",
  "tests",
  "test-support",
  "__fixtures__",
  "generated",
  "node_modules",
  "dist",
  "coverage",
  "artifacts",
]);
function production(file: string): boolean {
  return (
    ROOTS.some((root) => file.startsWith(`${root}/`)) &&
    !file.split("/").some((part) => EXCLUDED.has(part) || part.startsWith(".")) &&
    /\.(?:[cm]?[jt]s|[jt]sx)$/.test(file) &&
    !/\.(?:test|spec|d)\.[cm]?[jt]sx?$/.test(file)
  );
}

/** Read source roots, never installed dependencies or build output. */
export function readDependencyProject(root: string): DependencyProject {
  const workspace = readFileSync(join(root, "pnpm-workspace.yaml"), "utf8");
  const packageSection = workspace.match(/^packages:[ \t]*\r?\n((?:[ \t]+[^\n]*(?:\n|$))*)/m);
  const declaredPatterns = packageSection?.[1].trim().split(/\r?\n/);
  if (
    !declaredPatterns ||
    declaredPatterns.length !== 1 ||
    !/^-\s*["']?packages\/\*["']?$/.test(declaredPatterns[0].trim())
  ) {
    throw new Error("Workspace patterns changed; update the dependency boundary source roots");
  }
  const packageNames = readdirSync(join(root, "packages"), { withFileTypes: true })
    .filter(
      (entry) =>
        entry.isDirectory() && existsSync(join(root, "packages", entry.name, "package.json")),
    )
    .map((entry) => entry.name)
    .sort();
  if (packageNames.join(",") !== "domain,ui") {
    throw new Error(
      `Workspace package roots changed: ${packageNames.join(",")}; update the dependency boundary policy`,
    );
  }
  const files = new Map<string, string>();
  const visit = (directory: string) => {
    for (const entry of readdirSync(join(root, directory), { withFileTypes: true })) {
      if (
        entry.name.startsWith(".") ||
        ["node_modules", "dist", "coverage", "artifacts"].includes(entry.name)
      )
        continue;
      const file = `${directory}/${entry.name}`;
      if (entry.isDirectory()) visit(file);
      else if (entry.isFile())
        files.set(file, production(file) ? readFileSync(join(root, file), "utf8") : "");
    }
  };
  ROOTS.forEach(visit);
  files.set("package.json", "");
  const config: { compilerOptions: { paths: Record<string, string[]> } } = JSON.parse(
    readFileSync(join(root, "tsconfig.json"), "utf8"),
  );
  const packages = ["ui", "domain"].map((name) => {
    const directory = `packages/${name}`;
    const manifest: { name: string; exports: Record<string, string> } = JSON.parse(
      readFileSync(join(root, directory, "package.json"), "utf8"),
    );
    return { directory, name: manifest.name, exports: manifest.exports };
  });
  return { files, aliases: config.compilerOptions.paths, packages };
}
function substitute(pattern: string, value: string, replacement: string): string | null {
  const star = pattern.indexOf("*");
  if (star === -1) return pattern === value ? replacement : null;
  const prefix = pattern.slice(0, star),
    suffix = pattern.slice(star + 1);
  if (!value.startsWith(prefix) || !value.endsWith(suffix)) return null;
  return replacement.replace("*", value.slice(prefix.length, value.length - suffix.length));
}
function resolveTarget(project: DependencyProject, from: string, specifier: string): string | null {
  const clean = specifier.replace(/[?#].*$/, "");
  let candidates: string[] = [];
  if (clean.startsWith(".")) candidates = [posix.join(posix.dirname(from), clean)];
  else {
    for (const [alias, replacements] of Object.entries(project.aliases)) {
      candidates.push(
        ...replacements.flatMap((replacement) => {
          const match = substitute(alias, clean, replacement);
          return match === null ? [] : [match];
        }),
      );
    }
    const workspace = project.packages.find(
      (pkg) => clean === pkg.name || clean.startsWith(`${pkg.name}/`),
    );
    if (workspace) {
      const subpath = clean === workspace.name ? "." : `.${clean.slice(workspace.name.length)}`;
      const exact = workspace.exports[subpath];
      const matches = exact
        ? [exact]
        : Object.entries(workspace.exports).flatMap(([key, value]) => {
            const match = substitute(key, subpath, value);
            return match === null ? [] : [match];
          });
      candidates = matches.map((match) => posix.join(workspace.directory, match));
      if (!candidates.length) return null;
    } else if (!candidates.length)
      return clean.startsWith("@/") || clean.startsWith("@printstash/") ? null : clean;
  }
  for (const candidate of candidates) {
    const base = posix.normalize(candidate);
    const stem = base.replace(/\.[cm]?jsx?$/, "");
    const paths = [
      base,
      ...[
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        "/index.ts",
        "/index.tsx",
        "/index.js",
      ].map((ext) => stem + ext),
    ];
    const found = paths.find((file) => project.files.has(file));
    if (found) return found;
  }
  return null;
}
function feature(file: string): string | null {
  return file.startsWith("src/features/") ? file.split("/")[2] : null;
}
function composition(file: string): boolean {
  return file.startsWith("src/pages/") || ["src/main.tsx", "src/router.tsx"].includes(file);
}
function boundary(edge: DependencyEdge, packages: readonly WorkspacePackage[]): string | null {
  const { from, target } = edge;
  const targetFeature = feature(target);
  if (
    target
      .split("/")
      .some((part) => ["__tests__", "tests", "test-support", "__fixtures__"].includes(part)) ||
    /\.(test|spec)\.[cm]?[jt]sx?$/.test(target)
  )
    return "Production cannot import test or fixture modules";
  const targetPackage = packages.find((pkg) => target.startsWith(`${pkg.directory}/`));
  if (
    targetPackage &&
    !from.startsWith(`${targetPackage.directory}/`) &&
    !(edge.specifier === targetPackage.name || edge.specifier.startsWith(`${targetPackage.name}/`))
  )
    return "Workspace consumers must use declared package exports";
  if (from.startsWith("packages/") && target.startsWith("src/"))
    return "Workspace packages cannot import app source";
  if (
    from.startsWith("packages/domain/") &&
    (target.startsWith("packages/ui/") || UI_FRAMEWORK_PACKAGES.has(packageName(target)))
  )
    return "Domain cannot depend on UI frameworks";
  if (from.startsWith("src/lib/api/")) {
    const lowLevel = [
      "src/lib/auth.ts",
      "src/lib/auth-store.ts",
      "src/lib/session-transport.ts",
      "src/lib/errors.ts",
    ];
    const allowed =
      target.startsWith("src/types/") ||
      target.startsWith("src/generated/") ||
      lowLevel.includes(target) ||
      (from !== "src/lib/api/request.ts" && target.startsWith("src/lib/api/"));
    if (!allowed)
      return "Endpoint and transport dependencies must remain below query and application policy";
  }
  if (
    [
      "src/lib/session-transport.ts",
      "src/lib/auth-store.ts",
      "src/lib/auth.ts",
      "src/lib/events.ts",
    ].includes(from) &&
    (targetFeature || composition(target) || target.startsWith("src/components/"))
  )
    return "Session and event infrastructure cannot depend on application composition";
  if (feature(from) && composition(target)) return "Features cannot import route composition";
  if (targetFeature && feature(from) !== targetFeature && !FEATURE_PUBLIC_MODULES.has(target))
    return "Feature internals are private";
  if (
    from.startsWith("src/types/") &&
    !(
      target.startsWith("src/types/") ||
      target.startsWith("src/generated/") ||
      target.startsWith("packages/domain/")
    )
  )
    return "Shared contracts cannot depend on application implementation";
  return null;
}

function browserBranch(
  test: ESTree.Node,
  globals: ReadonlySet<ESTree.Node>,
  truthy: boolean,
): boolean {
  if (test.type !== "BinaryExpression") return false;
  const { operator } = test;
  const [probe, value] =
    test.left.type === "Literal" ? [test.right, test.left] : [test.left, test.right];
  if (
    probe.type !== "UnaryExpression" ||
    probe.operator !== "typeof" ||
    !globals.has(probe.argument) ||
    value.type !== "Literal"
  )
    return false;
  if (operator === "===" || operator === "==")
    return truthy ? value.value === "object" : value.value === "undefined";
  if (operator === "!==" || operator === "!=")
    return truthy ? value.value === "undefined" : value.value === "object";
  return false;
}

function portableRead(node: ESTree.Node, globals: ReadonlySet<ESTree.Node>): boolean {
  if (node.parent?.type === "UnaryExpression" && node.parent.operator === "typeof") return true;
  for (let child = node; child.parent; child = child.parent) {
    const parent = child.parent;
    if (parent.type === "TSTypeQuery" || parent.type === "TSTypeReference") return true;
    if (
      (parent.type === "IfStatement" || parent.type === "ConditionalExpression") &&
      child !== parent.test &&
      browserBranch(parent.test, globals, child === parent.consequent)
    )
      return true;
    if (
      parent.type === "LogicalExpression" &&
      child === parent.right &&
      parent.operator !== "??" &&
      browserBranch(parent.left, globals, parent.operator === "&&")
    )
      return true;
    if (parent.type === "BlockStatement" && child.type !== "FunctionDeclaration") {
      for (const statement of parent.body) {
        if (statement === child) break;
        if (statement.type !== "IfStatement" || !browserBranch(statement.test, globals, false))
          continue;
        const branch = statement.consequent;
        const exit = branch.type === "BlockStatement" ? branch.body.at(-1) : branch;
        if (exit?.type === "ReturnStatement" || exit?.type === "ThrowStatement") return true;
      }
    }
  }
  return false;
}

export const workerGlobals = defineRule({
  create(context) {
    return {
      Program() {
        const reads = new Map<ESTree.Node, string>();
        for (const reference of context.sourceCode.scopeManager.globalScope!.through) {
          const node = reference.identifier;
          if (node.type !== "Identifier" || !reference.isRead()) continue;
          if (node.name === "window" || node.name === "document") reads.set(node, node.name);
          const member = node.parent;
          if (
            node.name !== "globalThis" ||
            member?.type !== "MemberExpression" ||
            member.object !== node
          )
            continue;
          const key = member.property;
          const name = member.computed
            ? key.type === "Literal" && key.value
            : key.type === "Identifier" && key.name;
          if (name === "window" || name === "document") reads.set(member, name);
        }
        const globals = new Set(reads.keys());
        for (const [node, name] of reads)
          if (!portableRead(node, globals))
            context.report({ node, message: `Workers cannot read ${name}` });
      },
    };
  },
});

/**
 * Walk each worker's runtime imports from its entry and report the first
 * main-thread module on every path. Type-only edges are erased, and a nested
 * worker is its own entry.
 */
function inspectWorkerRealm(edges: readonly DependencyEdge[], files: ReadonlyMap<string, string>) {
  const workerFiles = new Set<string>();
  const runtime = new Map<string, DependencyEdge[]>();
  for (const edge of edges)
    if (!edge.typeOnly && edge.kind !== "worker")
      runtime.set(edge.from, [...(runtime.get(edge.from) ?? []), edge]);
  const entries = [
    ...new Set(edges.filter((edge) => edge.kind === "worker").map((edge) => edge.target)),
  ].sort();
  const reported = new Set<DependencyEdge>();
  const diagnostics: DependencyDiagnostic[] = [];
  for (const entry of entries) {
    const paths = new Map<string, string[]>([[entry, [entry]]]);
    const queue = [entry];
    for (const file of queue) {
      if (files.has(file)) workerFiles.add(file);
      for (const edge of runtime.get(file) ?? []) {
        const path = [...paths.get(file)!, edge.target];
        if (mainThreadOnly(edge.target)) {
          if (reported.has(edge)) continue;
          reported.add(edge);
          diagnostics.push({
            code: "boundary",
            from: edge.from,
            line: edge.line,
            message: `Workers cannot load React or DOM modules: ${path.join(" -> ")}`,
          });
        } else if (!paths.has(edge.target)) {
          paths.set(edge.target, path);
          queue.push(edge.target);
        }
      }
    }
  }
  return { workerFiles, diagnostics };
}
export interface DependencyCycle {
  members: string[];
  edges: DependencyEdge[];
}
function cycles(files: readonly string[], edges: readonly DependencyEdge[]): DependencyCycle[] {
  const adjacency = new Map<string, DependencyEdge[]>(files.map((file) => [file, []]));
  for (const edge of edges) if (adjacency.has(edge.target)) adjacency.get(edge.from)?.push(edge);
  let next = 0;
  const ids = new Map<string, number>(),
    low = new Map<string, number>(),
    stack: string[] = [],
    active = new Set<string>();
  const result: DependencyCycle[] = [];
  function visit(file: string) {
    const id = next++;
    ids.set(file, id);
    low.set(file, id);
    stack.push(file);
    active.add(file);
    for (const edge of adjacency.get(file) ?? []) {
      if (!ids.has(edge.target)) {
        visit(edge.target);
        low.set(file, Math.min(low.get(file)!, low.get(edge.target)!));
      } else if (active.has(edge.target))
        low.set(file, Math.min(low.get(file)!, ids.get(edge.target)!));
    }
    if (low.get(file) !== ids.get(file)) return;
    const members: string[] = [];
    let member: string;
    do {
      member = stack.pop()!;
      active.delete(member);
      members.push(member);
    } while (member !== file);
    // Match the sorted file traversal without rescanning every edge for each component.
    members.sort();
    const group = new Set(members);
    const inside = members.flatMap((member) =>
      adjacency.get(member)!.filter((edge) => group.has(edge.target)),
    );
    // A singleton has an internal edge only when it imports itself.
    if (inside.length) result.push({ members, edges: inside });
  }
  for (const file of files) if (!ids.has(file)) visit(file);
  return result;
}

function literalString(expression: Expression) {
  if (
    expression.type === "Literal" &&
    (expression.raw?.startsWith('"') || expression.raw?.startsWith("'"))
  )
    return String(expression.value);
  if (expression.type === "TemplateLiteral" && expression.expressions.length === 0)
    return expression.quasis[0].value.cooked;
  return null;
}

function importMetaMember(expression: Argument | undefined, name: "url" | "glob"): boolean {
  return (
    expression?.type === "MemberExpression" &&
    !expression.computed &&
    expression.property.type === "Identifier" &&
    expression.property.name === name &&
    expression.object.type === "MetaProperty" &&
    expression.object.meta.name === "import" &&
    expression.object.property.name === "meta"
  );
}

function resourceGlob(argument: Argument | undefined): boolean {
  const patterns = argument?.type === "ArrayExpression" ? argument.elements : [argument];
  return (
    patterns.length > 0 &&
    patterns.every((pattern) => {
      if (!pattern || pattern.type === "SpreadElement") return false;
      const value = literalString(pattern);
      return (
        value != null &&
        /^[\w./@*!-]+\.(?:json|css|svg|png|jpe?g|gif|webp|avif|woff2?|txt|md)$/i.test(value)
      );
    })
  );
}

function readImports(project: DependencyProject, files: readonly string[]) {
  const edges: DependencyEdge[] = [],
    diagnostics: DependencyDiagnostic[] = [];
  for (const from of files) {
    const source = project.files.get(from)!;
    const parsed = parseSync(from, source, { lang: from.endsWith("x") ? "tsx" : "ts" });
    const lineAt = (start: number) => source.slice(0, start).split("\n").length;
    for (const error of parsed.errors)
      diagnostics.push({
        code: "parse",
        from,
        line: error.labels[0] ? lineAt(error.labels[0].start) : 1,
        message: error.message,
      });
    const add = (
      expression: Expression,
      start: number,
      kind: DependencyEdge["kind"],
      typeOnly: boolean,
      symbols: string[],
    ) => {
      const line = lineAt(start);
      const specifier = literalString(expression);
      if (specifier === null || specifier === undefined) {
        diagnostics.push({
          code: "computed",
          from,
          line,
          message: `Review unresolved ${kind} import: ${source.slice(expression.start, expression.end)}`,
        });
        return;
      }
      const target = resolveTarget(project, from, specifier);
      if (target === null) {
        diagnostics.push({
          code: "unresolved",
          from,
          line,
          message: `Cannot resolve ${specifier}`,
        });
        return;
      }
      edges.push({ from, line, specifier, target, kind, typeOnly, symbols: symbols.sort() });
    };
    new Visitor({
      ImportDeclaration(node) {
        add(
          node.source,
          node.start,
          "static",
          node.importKind === "type" ||
            (node.specifiers.length > 0 &&
              node.specifiers.every(
                (s) => s.type === "ImportSpecifier" && s.importKind === "type",
              )),
          node.specifiers.map((s) =>
            s.type === "ImportSpecifier"
              ? s.imported.type === "Identifier"
                ? s.imported.name
                : String(s.imported.value)
              : s.type === "ImportDefaultSpecifier"
                ? "default"
                : "*",
          ),
        );
      },
      ExportNamedDeclaration(node) {
        if (node.source)
          add(
            node.source,
            node.start,
            "reexport",
            node.exportKind === "type" ||
              (node.specifiers.length > 0 && node.specifiers.every((s) => s.exportKind === "type")),
            node.specifiers.map((s) =>
              s.local.type === "Identifier" ? s.local.name : String(s.local.value),
            ),
          );
      },
      ExportAllDeclaration(node) {
        add(node.source, node.start, "reexport", node.exportKind === "type", ["*"]);
      },
      ImportExpression(node) {
        add(node.source, node.start, "dynamic", false, ["*"]);
      },
      TSImportType(node) {
        add(node.source, node.start, "type", true, ["*"]);
      },
      TSImportEqualsDeclaration(node) {
        if (node.moduleReference.type === "TSExternalModuleReference")
          add(node.moduleReference.expression, node.start, "static", node.importKind === "type", [
            "*",
          ]);
      },
      CallExpression(node) {
        const argument = node.arguments[0];
        if (importMetaMember(node.callee, "glob") && !resourceGlob(argument))
          diagnostics.push({
            code: "computed",
            from,
            line: lineAt(node.start),
            message: "Cannot verify import.meta.glob dependencies. Import modules explicitly.",
          });
        if (node.callee.type !== "Identifier" || node.callee.name !== "require") return;
        if (argument && argument.type !== "SpreadElement")
          add(argument, node.start, "static", false, ["*"]);
      },
      NewExpression(node) {
        if (
          node.callee.type !== "Identifier" ||
          !["Worker", "SharedWorker"].includes(node.callee.name)
        )
          return;
        const url = node.arguments[0];
        if (
          node.callee.name === "Worker" &&
          from === "src/features/slicing/wasm/client.ts" &&
          url?.type === "Literal" &&
          url.value === "/api/v1/slicing/browser/runtime/host.0f3228fe296b95e5.js"
        ) {
          add(url, node.start, "worker", false, ["*"]);
          return;
        }
        if (
          url?.type === "NewExpression" &&
          url.callee.type === "Identifier" &&
          url.callee.name === "URL"
        ) {
          const module = url.arguments[0],
            base = url.arguments[1];
          if (module && module.type !== "SpreadElement" && importMetaMember(base, "url")) {
            add(module, node.start, "worker", false, ["*"]);
            return;
          }
        }
        diagnostics.push({
          code: "computed",
          from,
          line: lineAt(node.start),
          message: "Review worker URL that is not relative to import.meta.url",
        });
      },
    }).visit(parsed.program);
  }
  return { edges, diagnostics };
}

export function initialModules(project: DependencyProject, entry: string): Set<string> {
  const started = new Set([entry]);
  for (const file of started) {
    const { edges, diagnostics } = readImports(project, [file]);
    if (diagnostics.length) throw new Error(`${file}: ${diagnostics[0].message}`);
    for (const edge of edges)
      if (
        !edge.typeOnly &&
        (edge.kind === "static" || edge.kind === "reexport") &&
        project.files.has(edge.target) &&
        production(edge.target)
      )
        started.add(edge.target);
  }
  return started;
}

/** Fail closed on imports that cannot participate in the boundary proof. */
export function inspectDependencies(
  project: DependencyProject,
  exceptions: readonly MigrationException[] = MIGRATION_EXCEPTIONS,
) {
  const files = [...project.files.keys()].filter(production).sort();
  const { edges, diagnostics } = readImports(project, files);
  const used = new Set<MigrationException>();
  for (const edge of edges) {
    const violation = boundary(edge, project.packages);
    if (!violation) continue;
    const exception = exceptions.find(
      (item) =>
        item.from === edge.from &&
        item.target === edge.target &&
        [...item.symbols].sort().join("\0") === edge.symbols.join("\0") &&
        edge.kind === "static" &&
        !edge.typeOnly,
    );
    if (exception) used.add(exception);
    else
      diagnostics.push({
        code: "boundary",
        from: edge.from,
        line: edge.line,
        message: `${violation}: ${edge.target}`,
      });
  }
  const workers = inspectWorkerRealm(edges, project.files);
  diagnostics.push(...workers.diagnostics);
  for (const exception of exceptions)
    if (!used.has(exception))
      diagnostics.push({
        code: "stale-exception",
        from: exception.from,
        line: 1,
        message: `Remove unused migration exception for ${exception.target}: ${exception.removeBy}`,
      });
  const runtimeCycles = cycles(
    files,
    edges.filter((edge) => !edge.typeOnly),
  );
  const allCycles = cycles(files, edges);
  for (const group of runtimeCycles)
    diagnostics.push({
      code: "runtime-cycle",
      from: group.members[0],
      line: 1,
      message: group.members.join(" -> "),
    });
  for (const group of allCycles.filter((group) => group.edges.some((edge) => edge.typeOnly)))
    diagnostics.push({
      code: "type-cycle",
      from: group.members[0],
      line: 1,
      message: group.members.join(" -> "),
    });
  return { files, edges, diagnostics, runtimeCycles, allCycles, workerFiles: workers.workerFiles };
}
