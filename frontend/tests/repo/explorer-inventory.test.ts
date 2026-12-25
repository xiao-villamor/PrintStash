/**
 * Nothing that a user can change in the Library or on a printer escapes the explorer unnoticed.
 *
 * A new write in the web application must be named in the inventory, with the act that does it or
 * the reason why there is none. Otherwise the explorer covers less with each feature, and its
 * reports of finding nothing say more than was tried.
 */
// @vitest-environment node
import { readFileSync, readdirSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { ACTS } from "../e2e-real/explorer/domains";
import { APART, ELSEWHERE, type Elsewhere } from "../e2e-real/explorer/elsewhere";
import { BESIDES, HABITS, WRITES, type Entry } from "../e2e-real/explorer/library/inventory";
import { PRINTING_HABITS, PRINTING_WRITES } from "../e2e-real/explorer/printing/inventory";
import { writesOf, type Sources } from "../e2e-real/explorer/writes";

const ROOT = resolve(import.meta.dirname, "../../src");
const API = "lib/api/";

const sources: Sources = new Map(
  readdirSync(ROOT, { recursive: true, withFileTypes: true })
    .filter((file) => file.isFile() && /(?<!\.d)\.tsx?$/.test(file.name))
    .map((file) => join(file.parentPath, file.name))
    .filter((path) => !/__tests__|\/test-support\//.test(path))
    .map((path) => [relative(ROOT, path), readFileSync(path, "utf8")]),
);

type Table = Record<string, Record<string, Entry>>;

const habits = [HABITS, BESIDES, PRINTING_HABITS].flatMap((table): Entry[] => Object.values(table));
const entriesOf = (table: Table): [string, Entry][] =>
  Object.entries(table).flatMap(([module, writes]) =>
    Object.entries(writes).map(([write, entry]): [string, Entry] => [`${module}: ${write}`, entry]),
  );
const entries = [...entriesOf(WRITES), ...entriesOf(PRINTING_WRITES)];
const elsewhere = (table: Record<string, Elsewhere>): string[] =>
  Object.entries(table).flatMap(([module, { writes }]) =>
    writes.map((write) => `${module}: ${write}`),
  );
const listed = (found: Map<string, string[]>): string[] =>
  [...found].flatMap(([module, writes]) => writes.map((write) => `${module}: ${write}`));
const named = [...entries.map(([name]) => name), ...elsewhere(ELSEWHERE), ...elsewhere(APART)];

describe("the inventory of the explorer", () => {
  const { api, apart } = writesOf(sources);
  const found = [...listed(api), ...listed(apart)];

  it("names every write of the web application", () => {
    expect(found.filter((write) => !named.includes(write))).toEqual([]);
  });
  it("names nothing that is gone or listed twice", () => {
    expect(named.toSorted()).toEqual(found.toSorted());
  });
  it("calls a write unused only if no screen names it", () => {
    const screens = [...sources].filter(([path]) => !path.startsWith(API));
    const used = entries.filter(
      ([name, entry]) =>
        "unused" in entry &&
        screens.some(([, source]) =>
          new RegExp(String.raw`\b${name.split(": ")[1]}\b`).test(source),
        ),
    );
    expect(used.map(([name]) => name)).toEqual([]);
  });
  it("gives every act that changes something to cover", () => {
    const covered = new Set(
      [...entries.map(([, entry]) => entry), ...habits].flatMap((entry) =>
        "acts" in entry ? entry.acts : [],
      ),
    );
    const idle = Object.entries(ACTS)
      .filter(([, { does }]) => does === "change")
      .map(([name]) => name)
      .filter((name) => ![...covered].some((act) => act === name));
    expect(idle).toEqual([]);
  });
});

describe("writesOf", () => {
  const REQUEST = 'import { requestApi, sendAction, sendJson } from "@/lib/api/request";\n';
  const LOANS = "lib/api/loans.ts";
  const written = (files: Record<string, string>) => {
    const { api, apart } = writesOf(new Map(Object.entries(files)));
    return [...listed(api), ...listed(apart)];
  };

  it.each<{ form: string; files: Record<string, string>; writes: string[] }>([
    {
      form: "a function",
      files: {
        [LOANS]: `${REQUEST}export async function lend() { return sendJson("/x", "PUT"); }`,
      },
      writes: ["loans: lend"],
    },
    {
      form: "a constant",
      files: { [LOANS]: `${REQUEST}export const lend = () => sendAction("/x", "DELETE");` },
      writes: ["loans: lend"],
    },
    {
      form: "a request with a method",
      files: {
        [LOANS]: `${REQUEST}export const lend = () => requestApi("/x", { method: "POST" });`,
      },
      writes: ["loans: lend"],
    },
    {
      form: "a sender under another name",
      files: {
        [LOANS]:
          'import { sendJson as put } from "./request";\nexport const lend = () => put("/x", "PUT");',
      },
      writes: ["loans: lend"],
    },
    {
      form: "a helper of its module",
      files: {
        [LOANS]: `${REQUEST}const put = () => sendJson("/x", "PUT");\nexport const lend = () => put();`,
      },
      writes: ["loans: lend"],
    },
    {
      form: "a helper of another file",
      files: {
        "lib/send.ts": 'export const put = () => fetch("/x", { method: "PUT" });',
        [LOANS]: 'import { put } from "@/lib/send";\nexport const lend = () => put();',
      },
      writes: ["loans: lend", "lib/send.ts: put"],
    },
    {
      form: "a class",
      files: {
        [LOANS]: `${REQUEST}export class Loans { lend() { return sendJson("/x", "PUT"); } }`,
      },
      writes: ["loans: Loans"],
    },
    {
      form: "a list of exports",
      files: {
        [LOANS]: `${REQUEST}function lend() { return sendJson("/x", "PUT"); }\nexport { lend };`,
      },
      writes: ["loans: lend"],
    },
    {
      form: "a method that its caller gives",
      files: {
        [LOANS]: `${REQUEST}export const lend = (method: string) => requestApi("/x", { method });`,
      },
      writes: ["loans: lend"],
    },
    {
      form: "options that its caller gives",
      files: {
        [LOANS]: `${REQUEST}export const lend = (init: RequestInit) => requestApi("/x", init);`,
      },
      writes: ["loans: lend"],
    },
    {
      form: "options that its caller gives beside its own",
      files: {
        [LOANS]: `${REQUEST}export const lend = (init: RequestInit) => requestApi("/x", { ...init });`,
      },
      writes: ["loans: lend"],
    },
    {
      form: "a folder that its module offers again",
      files: {
        [LOANS]: 'export { lend } from "./loans/put";',
        "lib/api/loans/put.ts": `import { sendJson } from "../request";\nexport const lend = () => sendJson("/x", "PUT");`,
      },
      writes: ["loans/put: lend"],
    },
    {
      form: "a component that fetches",
      files: {
        "components/loan.tsx": 'export const Loan = () => fetch("/x", { method: "POST" });',
      },
      writes: ["components/loan.tsx: Loan"],
    },
    {
      form: "a component that sends a request",
      files: {
        "components/loan.tsx": `${REQUEST}export function Loan() { return <button onClick={() => requestApi("/x", { method: "DELETE" })} />; }`,
      },
      writes: ["components/loan.tsx: Loan"],
    },
  ])("finds $form", ({ files, writes }) => {
    expect(written(files)).toEqual(writes);
  });
  it.each<{ form: string; source: string }>([
    { form: "a method that changes nothing", source: 'requestApi("/x", { method: "GET" })' },
    { form: "no method", source: 'requestApi("/x", { signal })' },
    { form: "no options", source: 'fetch("/x")' },
  ])("leaves out a request with $form", ({ source }) => {
    expect(written({ [LOANS]: `${REQUEST}export const list = () => ${source};` })).toEqual([]);
  });
});
