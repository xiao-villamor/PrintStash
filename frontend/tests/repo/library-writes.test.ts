/**
 * No library write bypasses the owner of what it makes stale.
 *
 * `libraryWrite` asks each write for the change it makes, and rereads when the
 * answer is lost. A write sent around it leaves the Library tree, or a page,
 * showing what is no longer true, and nothing at its call site looks wrong.
 */
import { readFileSync, readdirSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { parseSync, Visitor, type CallExpression, type Expression } from "oxc-parser";
import { describe, expect, it } from "vitest";

const ROOT = resolve(import.meta.dirname, "../..");
const API = ["models", "multipart-models", "taxonomy", "model-covers"].map(
  (name) => `src/lib/api/${name}.ts`,
);
const OWNERS = new Set(["libraryWrite", "change", "chunks", "saveFiles"]);
const EXEMPT = {
  createManualPrintJob: "print history has its own publication",
  updatePrintFailureCategory: "print history has its own publication",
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
} as const satisfies Record<string, string>;

function parse(path: string, source: string) {
  const { program, errors } = parseSync(path, source);
  if (errors.length) throw new Error(`${path}: ${errors[0]?.message}`);
  return program;
}

function nameOf(node: Expression | CallExpression["arguments"][number]): string | null {
  if (node.type === "Identifier") return node.name;
  if (node.type === "MemberExpression" && !node.computed && node.property.type === "Identifier")
    return node.property.name;
  return null;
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

function bypasses(path: string, source: string, writes: ReadonlySet<string>): string[] {
  if (!source.includes('"@/lib/api') || ![...writes].some((name) => source.includes(name)))
    return [];
  const program = parse(path, source);
  const imported = new Set<string>();
  for (const node of program.body)
    if (node.type === "ImportDeclaration" && node.source.value.startsWith("@/lib/api"))
      for (const { local } of node.specifiers) imported.add(local.name);
  const found: string[] = [];
  let owned = 0;
  const report = (node: Parameters<typeof nameOf>[0]) => {
    const name = nameOf(node);
    const origin = node.type === "MemberExpression" ? nameOf(node.object) : name;
    if (owned === 0 && name && origin && writes.has(name) && imported.has(origin))
      found.push(`${path}: ${name}`);
  };
  const isOwner = (node: CallExpression) => OWNERS.has(nameOf(node.callee) ?? "");
  new Visitor({
    CallExpression(node) {
      if (isOwner(node)) owned += 1;
      report(node.callee);
      for (const argument of node.arguments) report(argument);
    },
    "CallExpression:exit"(node) {
      if (isOwner(node)) owned -= 1;
    },
  }).visit(program);
  return found;
}

const IMPORTS = 'import * as api from "@/lib/api/models"; import { updateModel } from "@/lib/api";';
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
  ])("catches $name", ({ source }) => {
    expect(bypasses("probe.ts", IMPORTS + source, new Set(["updateModel"]))).toEqual([
      "probe.ts: updateModel",
    ]);
  });

  it("accepts a write its owner runs", () => {
    const source = 'libraryWrite(client, "published", () => updateModel(1, patch, base));';

    expect(bypasses("probe.ts", IMPORTS + source, new Set(["updateModel"]))).toEqual([]);
  });
});
