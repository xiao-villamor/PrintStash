/**
 * Nothing that a user can change in the Library escapes the explorer unnoticed.
 *
 * A new write in the web application must be named in the inventory, with the act that does it or
 * the reason why there is none. Otherwise the explorer covers less with each feature, and its
 * reports of finding nothing say more than was tried.
 */
import { readFileSync, readdirSync } from "node:fs";
import { basename, join, relative, resolve } from "node:path";
import { parseSync } from "oxc-parser";
import { describe, expect, it } from "vitest";
import { ACTS } from "../e2e-real/explorer/domains";
import { ELSEWHERE, HABITS, WRITES, type Entry } from "../e2e-real/explorer/library/inventory";

const ROOT = resolve(import.meta.dirname, "../../src");
const API = join(ROOT, "lib/api");
const SENDS = /\bsend(?:Json|Action|Form\w*)\b|\bmethod\b(?!: "GET")/;
const SENDERS = ["request.ts", "index.ts"];
const APART = ["components/printer-console.tsx", "features/printers/inspection.ts"];

type Piece = { name: string; exported: boolean; text: string };

function piecesOf(source: string): Piece[] {
  const { program, errors } = parseSync("api.ts", source);
  if (errors.length) throw new Error(errors[0]?.message);
  return program.body.flatMap((node): Piece[] => {
    const exported = node.type === "ExportNamedDeclaration";
    const declared = exported ? node.declaration : node;
    if (declared?.type === "FunctionDeclaration" && declared.id)
      return [
        { name: declared.id.name, exported, text: source.slice(declared.start, declared.end) },
      ];
    if (declared?.type !== "VariableDeclaration") return [];
    return declared.declarations.flatMap(({ id, start, end }) =>
      id.type === "Identifier" ? [{ name: id.name, exported, text: source.slice(start, end) }] : [],
    );
  });
}

function writesIn(source: string): string[] {
  const pieces = piecesOf(source);
  let sending = pieces.filter(({ text }) => SENDS.test(text));
  for (let before = -1; before < sending.length;) {
    before = sending.length;
    const names = sending.map(({ name }) => name);
    sending = pieces.filter(
      (piece) =>
        sending.includes(piece) ||
        names.some((name) => new RegExp(String.raw`\b${name}\b`).test(piece.text)),
    );
  }
  return sending.filter(({ exported }) => exported).map(({ name }) => name);
}

const modules = new Map(
  readdirSync(API)
    .filter((file) => file.endsWith(".ts") && !SENDERS.includes(file))
    .map((file): [string, string[]] => [
      basename(file, ".ts"),
      writesIn(readFileSync(join(API, file), "utf8")),
    ])
    .filter(([, writes]) => writes.length),
);

type Table = { [Module in string]: Record<string, Entry> };

const unnamed = (found: Map<string, string[]>, named: Table, elsewhere: Record<string, string>) =>
  [...found].flatMap(([module, writes]) =>
    module in elsewhere
      ? []
      : writes
          .filter((write) => !(write in (named[module] ?? {})))
          .map((write) => `${module}.${write}`),
  );

const entries = (table: Table): [string, Entry][] =>
  Object.entries(table).flatMap(([module, writes]) =>
    Object.entries(writes).map(([write, entry]): [string, Entry] => [`${module}.${write}`, entry]),
  );

const screens = readdirSync(ROOT, { recursive: true, withFileTypes: true })
  .filter((file) => file.isFile() && /\.tsx?$/.test(file.name))
  .map((file) => join(file.parentPath, file.name))
  .filter((path) => !path.startsWith(`${API}/`) && !/__tests__|\/test-support\//.test(path))
  .map((path) => ({ path: relative(ROOT, path), source: readFileSync(path, "utf8") }));

describe("the inventory of the Library", () => {
  it("names every write of the web application", () => {
    expect(unnamed(modules, WRITES, ELSEWHERE)).toEqual([]);
  });
  it("names nothing that is gone", () => {
    const gone = entries(WRITES).filter(([name]) => {
      const [module, write] = name.split(".");
      return !modules.get(module)?.includes(write);
    });
    expect(gone.map(([name]) => name)).toEqual([]);
    expect(Object.keys(ELSEWHERE).filter((module) => !modules.has(module))).toEqual([]);
  });
  it("calls a write unused only if no screen names it", () => {
    const used = entries(WRITES).filter(
      ([name, entry]) =>
        "unused" in entry &&
        screens.some(({ source }) =>
          new RegExp(String.raw`\b${name.split(".")[1]}\b`).test(source),
        ),
    );
    expect(used.map(([name]) => name)).toEqual([]);
  });
  it("gives every act that changes the Library something to cover", () => {
    const covered = new Set(
      [...entries(WRITES).map(([, entry]) => entry), ...Object.values(HABITS)].flatMap((entry) =>
        "acts" in entry ? entry.acts : [],
      ),
    );
    const idle = Object.entries(ACTS)
      .filter(([, { does }]) => does === "change")
      .map(([name]) => name)
      .filter((name) => ![...covered].some((act) => act === name));
    expect(idle).toEqual([]);
  });
  it("looks where the web application sends its changes", () => {
    const apart = screens
      .filter(({ source }) => /\bsend(?:Json|Action|Form\w*)\b/.test(source))
      .map(({ path }) => path);
    expect(apart.toSorted()).toEqual(APART);
  });

  it.each([
    {
      name: "a function",
      source: 'export async function lend() { return sendJson("/x", "PUT"); }',
    },
    { name: "a constant", source: 'export const lend = () => sendAction("/x", "DELETE");' },
    {
      name: "a request",
      source: 'export const lend = () => requestApi("/x", { method: "POST" });',
    },
    { name: "a method given", source: "export const lend = (method: string) => go({ method });" },
    {
      name: "a helper",
      source: 'const put = () => sendJson("/x", "PUT"); export function lend() { return put(); }',
    },
  ])("misses $name that is not named", ({ source }) => {
    const found = new Map([["models", writesIn(source)]]);
    expect(unnamed(found, { models: {} }, ELSEWHERE)).toEqual(["models.lend"]);
  });
  it("misses a new module", () => {
    expect(unnamed(new Map([["loans", ["lend"]]]), WRITES, ELSEWHERE)).toEqual(["loans.lend"]);
  });
  it("leaves out what only reads", () => {
    expect(writesIn('export const list = () => getJson("/x", { method: "GET" });')).toEqual([]);
  });
});
