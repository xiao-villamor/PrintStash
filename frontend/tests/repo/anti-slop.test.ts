/**
 * Exercise the shipped anti-slop rules through Oxlint so a missing diagnostic
 * or a false positive on a permitted alternative breaks the repository gate.
 */
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { beforeAll, describe, expect, it } from "vitest";

const frontend = resolve(__dirname, "../..");
const spread = "no-conditional-empty-object-spread";
const direct = [
  ["no-chained-type-assertions", "export const x = input as A as B", "export const x = input"],
  [
    spread,
    "export const x = { ...(ok ? props : {}) }",
    "export const x = { ...(ok ? props : defaults) }",
  ],
  [
    "no-effect-derived-state",
    'import { useState, useEffect } from "react"; export function useName(name: string) { const [copy, setCopy] = useState(""); useEffect(() => { setCopy(name) }, [name]); return copy }',
    "export function useName(name: string) { return name }",
  ],
  [
    "no-effect-parent-notice",
    'import { useEffect } from "react"; export function useNotice(size: number, onSize: (size: number) => void) { useEffect(() => onSize(size), [size, onSize]) }',
    "export function resize(size: number, onSize: (size: number) => void) { onSize(size) }",
  ],
  [
    "no-effect-session-listener",
    'import { useEffect } from "react"; import { onAuthChange } from "@/lib/auth-store"; export function useClear(clear: () => void) { useEffect(() => onAuthChange(clear), [clear]) }',
    'import { onAuthChange } from "@/lib/auth-store"; onAuthChange(() => cache.clear())',
  ],
  [
    "no-effect-store-copy",
    'import { useEffect, useState } from "react"; import { list, subscribe } from "./store"; export function useList() { const [items, setItems] = useState(list); useEffect(() => subscribe(() => setItems(list())), []); return items }',
    'import { useSyncExternalStore } from "react"; import { list, subscribe } from "./store"; export function useList() { return useSyncExternalStore(subscribe, list) }',
  ],
  ["no-known-value-widening", "export const x: unknown = 1", "export const x = 1"],
  [
    "no-module-mocking",
    'import { vi } from "vitest"; vi.mock("./api")',
    "export function run(vi: Recorder) { vi.mock() }",
  ],
  [
    "no-object-parameters",
    "export type Read = (x: object) => string",
    "export type Read = (x: Model) => string",
  ],
  ["no-reflect-apply", "Reflect.apply(fn, null, [])", "fn()"],
  ["no-reflect-get", 'Reflect["get"](x, key)', "export const value = x[key]"],
  ["no-runtime-typeof", "export const kind = typeof input", "export const kind = input.kind"],
  ["no-shape-in-symbol-names", "export const ModelShape = 1", "export const ModelId = 1"],
  [
    "no-unknown-parameters",
    "export type Read = (x: unknown) => string",
    "export type Read = (cause: unknown) => string",
  ],
  ["no-unknown-returns", "export type Read = () => unknown", "export type Read = () => Model"],
  ["no-unknown-type-aliases", "export type Input = unknown", "export type Input = Model"],
  [
    "no-unsafe-dictionary-type",
    "export type Values = Record<string, unknown>",
    "export type Values = Record<Key, string>",
  ],
  [
    "no-widen-then-assert",
    "const x: unknown = 1; export const id = x as number",
    "const x = 1; export const id = x",
  ],
  [
    "require-safety-comment-for-type-assertion",
    "export const x = input as Model",
    "export const x = 1 as const",
  ],
] as const;

const violations = [
  ["aliased get", "const R = Reflect; R.get(x, key)", "no-reflect-get"],
  ["aliased computed apply", 'const R = Reflect; R["apply"](fn, null, [])', "no-reflect-apply"],
  [
    "outer global alias",
    "const R = Reflect; export function read(Reflect: Reader) { return R.get(Reflect, key) }",
    "no-reflect-get",
  ],
  ["named alternate", "const empty = {}; export const x = { ...(ok ? props : empty) }", spread],
  [
    "unrelated eval key",
    "export const metadata = { eval: true }; const empty = {}; export const x = { ...(ok ? props : empty) }",
    spread,
  ],
  [
    "named consequent",
    "export function build() { const empty = {}; return { ...(ok ? empty : props) } }",
    spread,
  ],
] as const;

const controls = [
  ["local Reflect", "export function read(Reflect: Reader) { return Reflect.get(x, key) }"],
  [
    "local Reflect alias",
    "export function run(Reflect: Runner) { const R = Reflect; R.apply(fn, null, []) }",
  ],
  [
    "shadowed alias",
    "export const R = Reflect; export function read(R: Reader) { return R.get(x, key) }",
  ],
  ["mutable alias", "let R = Reflect; R = other; R.get(x, key)"],
  ["second alias", "const R = Reflect; const S = R; S.apply(fn, null, [])"],
  ["dynamic method", "const R = Reflect; R[method](x)"],
  ["destructured alias", "const { R } = Reflect; R.get(x, key)"],
  [
    "mutated fallback",
    "const empty = {}; empty.id = 1; export const x = { ...(ok ? props : empty) }",
  ],
  [
    "escaped fallback",
    "const empty = {}; fill(empty); export const x = { ...(ok ? props : empty) }",
  ],
  ["exported fallback", "export const empty = {}; export const x = { ...(ok ? props : empty) }"],
  [
    "separate export",
    "const empty = {}; export { empty }; export const x = { ...(ok ? props : empty) }",
  ],
  [
    "shadowed fallback",
    "export const empty = {}; export function build(empty: Options) { return { ...(ok ? props : empty) } }",
  ],
  ["populated fallback", "const empty = { id: 1 }; export const x = { ...(ok ? props : empty) }"],
  [
    "aliased fallback",
    "const empty = {}; const other = empty; other.id = 1; export const x = { ...(ok ? props : empty) }",
  ],
  [
    "mutable fallback",
    "let empty = {}; empty = props; export const x = { ...(ok ? props : empty) }",
  ],
  ["array spread", "const empty = {}; export const x = [ ...(ok ? props : empty) ]"],
] as const;

interface Diagnostic {
  filename: string;
  code: string;
  severity: string;
}

const invalid = [...direct.map(([rule, source]) => [rule, source, rule] as const), ...violations];
const valid = [...direct.map(([rule, , source]) => [rule, source] as const), ...controls];

const dynamicMutation =
  'const empty = {}; eval("empty.id = 1"); export const x = { ...(ok ? props : empty) }';

function lint() {
  const root = mkdtempSync(join(tmpdir(), "anti-slop-"));
  try {
    const sources = [...invalid, ...valid].map(([, source]) => source);
    const files = [...sources, dynamicMutation].map((source, index) => {
      const file = join(root, `case-${index}.ts`);
      writeFileSync(file, source);
      return file;
    });
    const result = spawnSync(
      join(frontend, "node_modules/.bin/oxlint"),
      ["--threads=1", "-f", "json", "-c", ".oxlintrc.json", ...files],
      { cwd: frontend, encoding: "utf8" },
    );
    if (result.error) throw result.error;
    if (result.status !== 1) throw new Error(result.stderr || result.stdout);
    const report: { number_of_files: number; diagnostics: Diagnostic[] } = JSON.parse(
      result.stdout,
    );
    expect(report.number_of_files).toBe(files.length);
    return files.map((file) => report.diagnostics.filter((entry) => entry.filename === file));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

describe("anti-slop", () => {
  let findings: Diagnostic[][];
  beforeAll(() => {
    findings = lint();
  });

  it("covers every configured rule", () => {
    const config: { rules: object } = JSON.parse(
      readFileSync(join(frontend, ".oxlintrc.json"), "utf8"),
    );

    const configured = Object.keys(config.rules).filter((key) => key.startsWith("anti-slop/"));

    expect(direct.map(([rule]) => `anti-slop/${rule}`).sort()).toEqual(configured.sort());
  });

  it.each(invalid.map(([name, , rule], index) => ({ name, rule, index })))(
    "reports $name",
    ({ rule, index }) => {
      expect(findings[index]).toContainEqual(
        expect.objectContaining({ code: `anti-slop(${rule})`, severity: "error" }),
      );
    },
  );

  it.each(valid.map(([name], index) => ({ name, index })))("allows $name", ({ index }) => {
    expect(findings[invalid.length + index]).toEqual([]);
  });

  it("defers dynamic fallback mutation to no-eval", () => {
    expect(findings.at(-1)?.map((entry) => entry.code)).toEqual(["eslint(no-eval)"]);
  });
});
