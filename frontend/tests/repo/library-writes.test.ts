/**
 * No library write bypasses the owner of what it makes stale.
 *
 * `libraryWrite` asks each write for the change it makes, and rereads when the
 * answer is lost. A write sent around it leaves the Library tree, or a page,
 * showing what is no longer true, and nothing at its call site looks wrong.
 */
import { readFileSync, readdirSync } from "node:fs";
import { join, posix, relative, resolve } from "node:path";
import { parseSync, Visitor, type Node } from "oxc-parser";
import { describe, expect, it } from "vitest";

const ROOT = resolve(import.meta.dirname, "../..");
const API = [
  "models",
  "multipart-models",
  "taxonomy",
  "model-covers",
  "provenance",
  "documents",
].map((name) => `src/lib/api/${name}.ts`);
const OWNER = { module: "src/lib/library-changes", name: "libraryWrite" };
const WRAPPERS = new Map([
  ["src/features/library/batch-edits.ts", ["attempt", "chunks"]],
  ["src/features/library/taxonomy.ts", ["change"]],
  ["src/components/model-detail/files-tab.tsx", ["saveFiles"]],
]);
const INJECTED = new Map([
  ["src/features/library/provenance.ts", "sourceApi"],
  ["src/pages/inbox-detail.tsx", "defaultInboxDetailApi"],
]);
const EXEMPT = {
  createManualPrintJob: "print history has its own publication",
  updatePrintFailureCategory: "print history has its own publication",
  reviewPrintJob: "print history has its own publication",
  importPrintJobsFromPrinter: "print history has its own publication",
  regenerateModelPreviews: "queued; preview activity follows it",
  regenerateCollectionThumbnails: "queued; preview activity follows it",
  importLibraryArchive: "queued; its completion declares the ingest",
  ingestOrca: "queued; its completion declares the ingest",
  ingestModel: "queued; its completion declares the ingest",
  ingestUrl: "queued; its completion declares the ingest",
  selectModelFiles: "queued; its completion declares the ingest",
  selectCollectionMembers: "queued; its completion declares the ingest",
  inspectArchive: "stages an archive; nothing enters the library",
  selectArchiveEntries: "queued; its completion declares the ingest",
  uploadCollectionImage: "an image nothing shows until a cover or description names it",
  updateCollectionPermission: "access settings own collection permissions",
  grantAllCollectionPermissions: "access settings own collection permissions",
  deleteCollectionPermission: "access settings own collection permissions",
  purgeExpiredTrash: "called by no screen",
  readTrashImpact: "reads which sets lose a part; nothing changes",
  uploadDocumentImage: "an image nothing shows until a document names it",
} as const satisfies Record<string, string>;

function parse(path: string, source: string) {
  const { program, errors } = parseSync(path, source);
  if (errors.length) throw new Error(`${path}: ${errors[0]?.message}`);
  return program;
}

const SENDS = /\b(?:sendJson|sendAction|sendForm\w*|saveCollection)\b|\bmethod: "(?!GET)/;

function writesOf(path: string, source: string): string[] {
  return parse(path, source).body.flatMap((node) =>
    node.type === "ExportNamedDeclaration" &&
    node.declaration?.type === "FunctionDeclaration" &&
    node.declaration.id &&
    SENDS.test(source.slice(node.start, node.end))
      ? [node.declaration.id.name]
      : [],
  );
}

function moduleOf(path: string, specifier: string): string {
  if (specifier.startsWith("@/")) return `src/${specifier.slice(2)}`;
  return specifier.startsWith(".") ? posix.join(posix.dirname(path), specifier) : specifier;
}

const INDEX = ["src/lib/api", "src/lib/api/index"];
function isApi(module: string): boolean {
  const path = module.replace(/\.ts$/, "");
  return INDEX.includes(path) || API.includes(`${path}.ts`);
}

function bypasses(path: string, source: string, writes: ReadonlySet<string>): string[] {
  const mentions = /\* as|\bimport\(|\bexport \*/.test(source);
  if (
    !source.includes("lib/api") ||
    !(mentions || [...writes].some((name) => source.includes(name)))
  )
    return [];
  const program = parse(path, source);
  const bound = new Map<string, string>();
  const namespaces = new Set<string>();
  const owners = new Set(WRAPPERS.get(path));
  const found: string[] = [];
  const report = (name: string) => found.push(`${path}: ${name}`);
  for (const node of program.body) {
    if (node.type === "ExportAllDeclaration" && isApi(moduleOf(path, node.source.value)))
      report("*");
    if (
      node.type === "ExportNamedDeclaration" &&
      node.source &&
      isApi(moduleOf(path, node.source.value))
    )
      for (const { local } of node.specifiers)
        if (local.type === "Identifier" && writes.has(local.name)) report(local.name);
    if (node.type !== "ImportDeclaration") continue;
    const module = moduleOf(path, node.source.value);
    for (const specifier of node.specifiers) {
      const imported =
        specifier.type === "ImportSpecifier" && specifier.imported.type === "Identifier"
          ? specifier.imported.name
          : null;
      if (module === OWNER.module && imported === OWNER.name) owners.add(specifier.local.name);
      if (!isApi(module)) continue;
      if (imported === null) namespaces.add(specifier.local.name);
      else if (writes.has(imported)) bound.set(specifier.local.name, imported);
    }
  }
  let accepted = 0;
  const names = new Set<Node>();
  const owns = (callee: Node) => callee.type === "Identifier" && owners.has(callee.name);
  const injects = (id: Node) => id.type === "Identifier" && id.name === INJECTED.get(path);
  new Visitor({
    ImportDeclaration: () => void (accepted += 1),
    "ImportDeclaration:exit": () => void (accepted -= 1),
    TSTypeQuery: () => void (accepted += 1),
    "TSTypeQuery:exit": () => void (accepted -= 1),
    CallExpression: (node) => void (accepted += Number(owns(node.callee))),
    "CallExpression:exit": (node) => void (accepted -= Number(owns(node.callee))),
    VariableDeclarator: (node) => void (accepted += Number(injects(node.id))),
    "VariableDeclarator:exit": (node) => void (accepted -= Number(injects(node.id))),
    ImportExpression(node) {
      if (node.source.type !== "Literal" || isApi(moduleOf(path, String(node.source.value))))
        report("import()");
    },
    Property(node) {
      if (!node.computed) names.add(node.key);
    },
    TSPropertySignature(node) {
      if (!node.computed) names.add(node.key);
    },
    MemberExpression(node) {
      if (node.computed || node.property.type !== "Identifier") return;
      names.add(node.property);
      if (node.object.type !== "Identifier" || !namespaces.has(node.object.name)) return;
      names.add(node.object);
      if (accepted === 0 && writes.has(node.property.name)) report(node.property.name);
    },
    Identifier(node) {
      if (accepted > 0 || names.has(node)) return;
      const write = bound.get(node.name);
      if (write) report(write);
      else if (namespaces.has(node.name)) report("*");
    },
  }).visit(program);
  return found;
}

const IMPORTS =
  'import * as api from "@/lib/api/models"; import { updateModel } from "@/lib/api"; import { libraryWrite } from "@/lib/library-changes";';
const PROBED = new Set(["updateModel"]);
const read = (path: string) => readFileSync(join(ROOT, path), "utf8");
const writes = API.flatMap((path) => writesOf(path, read(path)));

describe("library writes", () => {
  it("declares every one of them through its owner", () => {
    const declared = new Set(writes.filter((name) => !(name in EXEMPT)));
    const sources = readdirSync(join(ROOT, "src"), { recursive: true, withFileTypes: true })
      .filter((file) => file.isFile() && /\.tsx?$/.test(file.name))
      .map((file) => relative(ROOT, join(file.parentPath, file.name)))
      .filter((path) => !/__tests__|^src\/(?:lib\/api|test-support)\//.test(path));

    expect(sources.flatMap((path) => bypasses(path, read(path), declared))).toEqual([]);
  });

  it("exempts only writes that exist", () => {
    expect(Object.keys(EXEMPT).filter((name) => !writes.includes(name))).toEqual([]);
  });

  it.each([
    { name: "a direct call", source: "await updateModel(1, patch, base);" },
    { name: "a namespaced call", source: "await api.updateModel(1, patch, base);" },
    { name: "a write handed on", source: "useMutation(updateModel);" },
    { name: "a mutation's function", source: "useMutation({ mutationFn: updateModel });" },
    { name: "a shorthand property", source: "const commands = { updateModel };" },
    { name: "a write under a second name", source: "const save = updateModel;" },
    { name: "a write chosen by a condition", source: "const save = on ? updateModel : other;" },
    { name: "another function named change", source: "form.change(updateModel(1));" },
    { name: "a wrapper listed for another file", source: "change(() => updateModel(1));" },
  ])("catches $name", ({ source }) => {
    expect(bypasses("src/probe.ts", IMPORTS + source, PROBED)).toEqual([
      "src/probe.ts: updateModel",
    ]);
  });

  it.each([
    {
      name: "a renamed import",
      source: 'import { updateModel as save } from "@/lib/api/models"; await save(1);',
      reported: "updateModel",
    },
    {
      name: "a relative import",
      source: 'import * as api from "./lib/api/models"; await api.updateModel(1);',
      reported: "updateModel",
    },
    {
      name: "a re-export",
      source: 'export { updateModel } from "@/lib/api/models";',
      reported: "updateModel",
    },
    {
      name: "a lazy import",
      source: 'const { updateModel } = await import("@/lib/api/models");',
      reported: "import()",
    },
    {
      name: "a computed member",
      source: 'import * as api from "@/lib/api/models"; await api[name](1);',
      reported: "*",
    },
    {
      name: "an owner's name from elsewhere",
      source:
        'import { updateModel } from "@/lib/api"; import { libraryWrite } from "./mine"; libraryWrite(() => updateModel(1));',
      reported: "updateModel",
    },
  ])("catches $name", ({ source, reported }) => {
    expect(bypasses("src/probe.ts", source, PROBED)).toEqual([`src/probe.ts: ${reported}`]);
  });

  it.each([
    {
      name: "a write its owner runs",
      source: 'libraryWrite(client, "published", () => updateModel(1, patch, base));',
    },
    { name: "a type", source: "type Args = Parameters<typeof updateModel>;" },
    { name: "a command of the same name", source: "commands.updateModel(1);" },
  ])("accepts $name", ({ source }) => {
    expect(bypasses("src/probe.ts", IMPORTS + source, PROBED)).toEqual([]);
  });

  it("lists only wrappers that run the owner", () => {
    const idle = [...WRAPPERS.keys()].filter((path) => !/\blibraryWrites?\(/.test(read(path)));

    expect(idle).toEqual([]);
  });
});
