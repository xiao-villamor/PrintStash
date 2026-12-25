/**
 * `anti-slop/no-effect-derived-state` rejects, in the production lint, a
 * `useEffect` whose only job is an exact copy of render inputs into local
 * `useState`. It also rejects the retired Library inspector broadcast.
 * The informative `lint:effects` command also warns about review
 * candidates, such as guarded resets when a dialog opens, that need an owner
 * decision. Every fixture is linted by the installed Oxlint through the shipped
 * configs, and results are read from its JSON report.
 */
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterAll, beforeAll, describe, expect, expectTypeOf, it } from "vitest";

import type { useNavigationShell } from "@/lib/navigation-shell";

const FRONTEND_ROOT = resolve(__dirname, "../..");
const OXLINT = join(FRONTEND_ROOT, "node_modules/.bin/oxlint");
const PRODUCTION_CONFIG = join(FRONTEND_ROOT, ".oxlintrc.json");
const EFFECTS_CONFIG = join(FRONTEND_ROOT, "scripts/oxlint-effects.json");
const RULE = "anti-slop(no-effect-derived-state)";
const RENDER_TOTAL = "const total = items.length";

// The old shell setter is already excluded by TypeScript. The window event
// crossed no import boundary, so guard its producer without banning listeners.
const inspectorPublication = `
  window.dispatchEvent(new CustomEvent("printstash:library-inspector-state", {
    detail: { available: inspectorAvailable, open: inspectorOpen },
  }));`;

function inspectorPublisher(imports: string, hook: string, parameters = "") {
  return `
${imports}
export function useInspector(inspectorAvailable: boolean, inspectorOpen: boolean${parameters}) {
  ${hook}(() => {${inspectorPublication}
  }, [inspectorAvailable, inspectorOpen]);
}`;
}

const effectImport = 'import { useEffect } from "react";';
const inspectorFixtures = {
  modelGrid: inspectorPublisher(effectImport, "useEffect"),
  aliasedPublisher: inspectorPublisher('import { useEffect as useSync } from "react";', "useSync"),
  namespacePublisher: inspectorPublisher('import * as R from "react";', "R.useEffect"),
};

const libraryFixtures = {
  renamedBroadcast: inspectorFixtures.modelGrid.replace(
    "printstash:library-inspector-state",
    "printstash:details-changed",
  ),
  savedViewsBefore: `
import { useEffect } from "react";
import { useNavigationShell } from "@/lib/navigation-shell";
export function SavedViewSelector({ railTrigger, open }: { railTrigger: boolean; open: boolean }) {
  const { setSavedViewsOpen } = useNavigationShell();
  useEffect(() => {
    if (!railTrigger) return;
    setSavedViewsOpen(open);
    return () => setSavedViewsOpen(false);
  }, [railTrigger, open, setSavedViewsOpen]);
  return null;
}`,
  savedViewsAfter: `
import { useEffect, useLayoutEffect, useRef } from "react";
import { useNavigationShell } from "@/lib/navigation-shell";
export function SavedViewSelector({ railTrigger, editing }: { railTrigger: boolean; editing: boolean }) {
  const { savedViewsMenu, setSavedViewsAvailable, closeSavedViews } = useNavigationShell();
  const open = railTrigger && savedViewsMenu !== null;
  useLayoutEffect(() => {
    if (!railTrigger) return;
    setSavedViewsAvailable(true);
    return () => setSavedViewsAvailable(false);
  }, [railTrigger, setSavedViewsAvailable]);
  const nameInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (editing) {
      nameInput.current?.focus();
      nameInput.current?.select();
    }
  }, [editing]);
  return open ? <input ref={nameInput} onBlur={closeSavedViews} /> : null;
}`,
  topBarBefore: `
import { useEffect, useState } from "react";
export function TopBar() {
  const [inspector, setInspector] = useState({ available: false, open: false });
  useEffect(() => {
    function update(event: Event) {
      if (!(event instanceof CustomEvent)) return;
      const detail = event.detail;
      setInspector({ available: detail.available, open: detail.open });
    }
    window.addEventListener("printstash:library-inspector-state", update);
    return () => window.removeEventListener("printstash:library-inspector-state", update);
  }, []);
  return inspector.available && <button aria-pressed={inspector.open}
    onClick={() => window.dispatchEvent(new Event("printstash:toggle-library-inspector"))} />;
}`,
  inspectorAfter: `
import { createPortal } from "react-dom";
import { useNavigationShell } from "@/lib/navigation-shell";
export function TopBar() {
  const { attachInspector } = useNavigationShell();
  return <div ref={attachInspector} />;
}
export function LibraryInspectorToggle({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const { inspectorHost } = useNavigationShell();
  return inspectorHost ? createPortal(<button aria-pressed={open} onClick={onToggle} />, inspectorHost) : null;
}`,
};

/** Exact copies: rejected by the production lint and reported by `lint:effects`. */
const exactFixtures = {
  directCopy: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  blockBody: `
import { useEffect, useState } from "react";
export function Title({ name }: { name: string }) {
  const [label, setLabel] = useState("");
  useEffect(() => {
    setLabel(\`Model \${name}\`);
  }, [name]);
  return label;
}`,
  conditionalValue: `
import { useEffect, useState } from "react";
export function Mode({ open, mode }: { open: boolean; mode: "send" | "queue" }) {
  const [current, setCurrent] = useState(mode);
  useEffect(() => setCurrent(open ? mode : "send"), [open, mode]);
  return current;
}`,
  memberDependency: `
import { useEffect, useState } from "react";
export function Basket(props: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(props.items?.length), [props.items]);
  return total;
}`,
  aliasedEffect: `
import { useEffect as useAfterRender, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useAfterRender(() => setTotal(items.length), [items]);
  return total;
}`,
  namespaceEffect: `
import * as React from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = React.useState(0);
  React.useEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  defaultEffect: `
import React, { useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  React.useEffect(function copy() {
    setTotal(items.length);
  }, [items]);
  return total;
}`,
  aliasedState: `
import { useEffect, useState as useLocal } from "react";
export function Basket({ items }: { items: string[] }) {
  const [count, updateCount] = useLocal(0);
  useEffect(() => updateCount(items.length), [items]);
  return count;
}`,
  customHook: `
import { useEffect, useState } from "react";
export function useTotal(items: string[]) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  setterInOwnDependencies: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items, setTotal]);
  return total;
}`,
  // A hook-rule suppression makes the React Compiler skip the whole component,
  // which silences Oxlint's react(set-state-in-effect) there.
  compilerSkipped: `
import { useEffect, useState } from "react";
export function Basket({ items, onOpen }: { items: string[]; onOpen: () => void }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items]);
  useEffect(() => {
    onOpen();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return total;
}`,
};

/** Review candidates: other production rules can still flag these effects. */
const reviewFixtures = {
  guardedCopy: `
import { useEffect, useState } from "react";
export function Composer({ open, preselectId }: { open: boolean; preselectId: number | null }) {
  const [selected, setSelected] = useState(0);
  useEffect(() => {
    if (open && preselectId != null) setSelected(preselectId);
  }, [open, preselectId]);
  return selected;
}`,
  guardedElse: `
import { useEffect, useState } from "react";
export function Mode({ open, mode }: { open: boolean; mode: "send" | "queue" }) {
  const [current, setCurrent] = useState(mode);
  useEffect(() => {
    if (open) {
      setCurrent(mode);
    } else setCurrent("send");
  }, [open, mode]);
  return current;
}`,
  setterCalledElsewhere: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items]);
  return <button onClick={() => setTotal(0)}>{total}</button>;
}`,
  setterInCallback: `
import { useCallback, useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items, setTotal]);
  const reset = useCallback(() => setTotal(0), [setTotal]);
  return [total, reset];
}`,
  twoSetters: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  const [empty, setEmpty] = useState(true);
  useEffect(() => {
    setTotal(items.length);
    setEmpty(items.length === 0);
  }, [items]);
  return [total, empty];
}`,
  mountSnapshot: `
import { useEffect, useState } from "react";
export function Draft({ initial }: { initial: string }) {
  const [text, setText] = useState("");
  useEffect(() => setText(initial), []);
  return text;
}`,
  triggerSnapshot: `
import { useEffect, useState } from "react";
export function Draft({ open, value }: { open: boolean; value: string }) {
  const [text, setText] = useState("");
  useEffect(() => setText(value), [open]);
  return text;
}`,
  narrowerDependency: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [first, setFirst] = useState<string[]>([]);
  useEffect(() => setFirst(items), [items.length]);
  return first;
}`,
  noDependencies: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length));
  return total;
}`,
  selfRead: `
import { useEffect, useState } from "react";
export function Counter({ step }: { step: number }) {
  const [count, setCount] = useState(0);
  useEffect(() => setCount(count + step), [count, step]);
  return count;
}`,
  moduleRead: `
import { useEffect, useState } from "react";
const LIMIT = 9;
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length + LIMIT), [items]);
  return total;
}`,
};

/** Effects with another job: allowed by both commands. */
const ignoredFixtures = {
  foreignPublisher: inspectorPublisher('import { useEffect } from "./scheduler";', "useEffect"),
  localWindow: inspectorPublisher(effectImport, "useEffect", ", window: EventTarget"),
  localEvent: inspectorPublisher(
    effectImport,
    "useEffect",
    ", CustomEvent: typeof globalThis.CustomEvent",
  ),
  staticNotification: `
import { useEffect } from "react";
export function useReady() {
  useEffect(() => {
    window.dispatchEvent(new CustomEvent("printstash:ready", { detail: { ready: true } }));
  }, []);
}`,
  adapterNotification: `
import { useEffect } from "react";
export function usePreview(read: () => number) {
  useEffect(() => {
    window.dispatchEvent(new CustomEvent("printstash:preview", { detail: { height: read() } }));
  }, [read]);
}`,
  externalEvent: `
import { useEffect } from "react";
export function usePreview(open: boolean) {
  useEffect(() => {
    window.dispatchEvent(new CustomEvent("preview-state", { detail: { available: true, open } }));
  }, [open]);
}`,
  cleanupPublication: `
import { useEffect } from "react";
export function useInspector() {
  useEffect(() => () => {
    window.dispatchEvent(new CustomEvent("printstash:library-inspector-state", {
      detail: { available: false, open: false },
    }));
  }, []);
}`,
  deferredPublication: `
import { useEffect } from "react";
export function useInspector(inspectorAvailable: boolean, inspectorOpen: boolean) {
  useEffect(() => {
    queueMicrotask(() => {${inspectorPublication}
    });
  }, [inspectorAvailable, inspectorOpen]);
}`,
  shadowedEffect: `
import { useState } from "react";
function useEffect(run: () => void, deps: unknown[]) {
  if (deps.length > 0) run();
}
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  homonymousEffect: `
import { useState } from "react";
import { useEffect } from "./scheduler";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  shadowedState: `
import { useEffect } from "react";
function useState<T>(value: T): [T, (next: T) => void] {
  return [value, (next) => console.info(next)];
}
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  shadowedSetter: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => {
    const setTotal = (value: number) => console.info(value);
    setTotal(items.length);
  }, [items]);
  return total;
}`,
  propSetter: `
import { useEffect } from "react";
export function Basket({ items, setTotal }: { items: string[]; setTotal: (n: number) => void }) {
  useEffect(() => setTotal(items.length), [items, setTotal]);
  return null;
}`,
  outerComponentSetter: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  function Row() {
    useEffect(() => setTotal(items.length), []);
    return null;
  }
  return [total, Row];
}`,
  sharedSetter: `
import { useEffect, useState } from "react";
import { Picker } from "./picker";
export function Strategy({ admin }: { admin: boolean }) {
  const [strategy, setStrategy] = useState("auto");
  useEffect(() => {
    if (!admin) setStrategy("manual");
  }, [admin]);
  return <Picker value={strategy} onChange={setStrategy} />;
}`,
  cleanup: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => {
    setTotal(items.length);
    return () => setTotal(0);
  }, [items]);
  return total;
}`,
  subscription: `
import { useEffect, useState } from "react";
export function Width({ target }: { target: HTMLElement }) {
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const observer = new ResizeObserver((entries) => setWidth(entries.length));
    observer.observe(target);
    return () => observer.disconnect();
  }, [target]);
  return width;
}`,
  timer: `
import { useEffect, useState } from "react";
export function Delayed({ value }: { value: string }) {
  const [shown, setShown] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setShown(value), 200);
    return () => clearTimeout(id);
  }, [value]);
  return shown;
}`,
  promise: `
import { useEffect, useState } from "react";
export function Remote({ load }: { load: () => Promise<string> }) {
  const [text, setText] = useState("");
  useEffect(() => {
    void load().then((value) => setText(value));
  }, [load]);
  return text;
}`,
  asyncEffect: `
import { useEffect, useState } from "react";
export function Remote({ value }: { value: string }) {
  const [text, setText] = useState("");
  useEffect(async () => {
    setText(value);
  }, [value]);
  return text;
}`,
  generatorCallback: `
import { useEffect, useState } from "react";
export function Remote({ value }: { value: string }) {
  const [text, setText] = useState("");
  useEffect(function* () {
    setText(value);
  }, [value]);
  return text;
}`,
  gpuAdapter: `
import { useEffect, useState } from "react";
export function Viewer({ geometry }: { geometry: { dispose(): void } }) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    setReady(geometry !== null);
    return () => geometry.dispose();
  }, [geometry]);
  return ready;
}`,
  functionalUpdater: `
import { useEffect, useState } from "react";
export function Counter({ tick }: { tick: number }) {
  const [count, setCount] = useState(0);
  useEffect(() => setCount((current) => current + tick), [tick]);
  return count;
}`,
  callInValue: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: number[] }) {
  const [total, setTotal] = useState(0);
  useEffect(() => setTotal(items.reduce((sum, item) => sum + item, 0)), [items]);
  return total;
}`,
  callInGuard: `
import { useEffect, useState } from "react";
export function Selection({ ids, selected }: { ids: number[]; selected: number }) {
  const [current, setCurrent] = useState(selected);
  useEffect(() => {
    if (!ids.includes(current)) setCurrent(ids[0]);
  }, [ids, current]);
  return current;
}`,
  deleteInValue: `
import { useEffect, useState } from "react";
export function Draft({ draft }: { draft: { note?: string } }) {
  const [cleared, setCleared] = useState(false);
  useEffect(() => setCleared(delete draft.note), [draft]);
  return cleared;
}`,
  setterWrapper: `
import { useEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  const update = (value: number) => setTotal(value);
  useEffect(() => update(items.length), [items]);
  return total;
}`,
  mixedStatements: `
import { useEffect, useState } from "react";
export function Basket({ items, track }: { items: string[]; track: (n: number) => void }) {
  const [total, setTotal] = useState(0);
  useEffect(() => {
    track(items.length);
    setTotal(items.length);
  }, [items, track]);
  return total;
}`,
  layoutEffect: `
import { useLayoutEffect, useState } from "react";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useState(0);
  useLayoutEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  refRead: `
import { useEffect, useRef, useState } from "react";
export function Measure() {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => setWidth(box.current?.offsetWidth ?? 0), []);
  return <div ref={box}>{width}</div>;
}`,
  computedRefRead: `
import { useEffect, useRef, useState } from "react";
export function Measure() {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => setWidth(box["current"]?.offsetWidth ?? 0), [box]);
  return <div ref={box}>{width}</div>;
}`,
  globalRead: `
import { useEffect, useState } from "react";
export function Viewport({ gutter }: { gutter: number }) {
  const [width, setWidth] = useState(0);
  useEffect(() => setWidth(window.innerWidth - gutter), [gutter]);
  return width;
}`,
  storedStateHook: `
import { useEffect } from "react";
import { useStoredState } from "./stored-state";
export function Basket({ items }: { items: string[] }) {
  const [total, setTotal] = useStoredState("total", 0);
  useEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  reassignedSetter: `
import { useEffect, useState } from "react";
export function Basket({ items, publish }: { items: string[]; publish: (n: number) => void }) {
  let [total, setTotal] = useState(0);
  if (items.length > 9) setTotal = publish;
  useEffect(() => setTotal(items.length), [items]);
  return total;
}`,
  stateValueCall: `
import { useEffect, useState } from "react";
export function Runner({ items, run }: { items: string[]; run: (n: number) => void }) {
  const [apply] = useState(() => run);
  useEffect(() => apply(items.length), [items]);
  return null;
}`,
  mountFlag: `
import { useEffect, useState } from "react";
export function Reveal() {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  return mounted;
}`,
};

type ExactName = keyof typeof exactFixtures;
type ReviewName = keyof typeof reviewFixtures;
type IgnoredName = keyof typeof ignoredFixtures;
type Diagnostic = {
  code?: string;
  severity: string;
  message: string;
  filename: string;
  labels: { span: { line: number } }[];
};
type LintRun = { status: number | null; files: number; diagnostics: Diagnostic[] };

const fixtures = {
  ...libraryFixtures,
  ...inspectorFixtures,
  ...exactFixtures,
  ...reviewFixtures,
  ...ignoredFixtures,
  renderTotal: `
export function Basket({ items }: { items: string[] }) {
  ${RENDER_TOTAL};
  return total;
}`,
};

let root = "";
let production: LintRun;
let informative: LintRun;

function fixturePath(name: string): string {
  return join(root, `${name}.tsx`);
}

function lint(args: string[]): LintRun {
  // Explicit paths keep the fixtures linted even when TMPDIR is a git-ignored directory.
  const result = spawnSync(OXLINT, ["-f", "json", ...args], {
    cwd: FRONTEND_ROOT,
    encoding: "utf8",
  });
  const report: { number_of_files: number; diagnostics: Diagnostic[] } = JSON.parse(result.stdout);
  return { status: result.status, files: report.number_of_files, diagnostics: report.diagnostics };
}

// Match `pnpm lint` on one file so other fixtures cannot determine the exit code.
function productionGate(name: keyof typeof fixtures): LintRun {
  return lint(["-c", PRODUCTION_CONFIG, "--deny-warnings", fixturePath(name)]);
}

beforeAll(() => {
  root = mkdtempSync(join(tmpdir(), "printstash-effect-lint-"));
  const files = Object.entries(fixtures).map(([name, source]) => {
    writeFileSync(fixturePath(name), `${source.trimStart()}\n`);
    return fixturePath(name);
  });
  production = lint(["-c", PRODUCTION_CONFIG, ...files]);
  informative = lint(["-c", EFFECTS_CONFIG, ...files]);
}, 60_000);

afterAll(() => {
  rmSync(root, { recursive: true, force: true });
});

function fileFindings(run: LintRun, name: string): Diagnostic[] {
  return run.diagnostics.filter((diagnostic) => diagnostic.filename === fixturePath(name));
}

function ruleFindings(run: LintRun, name: string): Diagnostic[] {
  return fileFindings(run, name).filter((diagnostic) => diagnostic.code === RULE);
}

function reportedLines(run: LintRun, name: string): number[] {
  return ruleFindings(run, name).map((diagnostic) => diagnostic.labels[0].span.line);
}

function severities(run: LintRun, name: string): string[] {
  return ruleFindings(run, name).map((diagnostic) => diagnostic.severity);
}

describe("Library state ownership", () => {
  it("keeps saved view visibility out of the shell setter API", () => {
    // Oxlint cannot infer the shell interface. pnpm typecheck checks this contract.
    expectTypeOf<ReturnType<typeof useNavigationShell>>().not.toHaveProperty("setSavedViewsOpen");
    expect(fileFindings(production, "savedViewsBefore")).toEqual([]);
    expect(fileFindings(informative, "savedViewsBefore")).toEqual([]);
  });

  it.each(["savedViewsAfter", "inspectorAfter", "topBarBefore"])(
    "accepts %s without inferring ownership from registration",
    (name) => {
      expect(fileFindings(production, name)).toEqual([]);
      expect(ruleFindings(informative, name)).toEqual([]);
    },
  );

  it.each(Object.keys(inspectorFixtures))(
    "rejects the retired inspector publication in %s",
    (name) => {
      const findings = fileFindings(production, name);

      expect(findings).toMatchObject([{ code: RULE, severity: "error" }]);
      expect(findings[0].message).toContain("LibraryInspectorToggle");
      expect(findings[0].message).toContain("inspectorHost");
    },
  );

  it("fails production lint on the inspector publication alone", () => {
    expect(productionGate("modelGrid").status).toBe(1);
  });

  it("reports the retired publication for review", () => {
    expect(severities(informative, "modelGrid")).toEqual(["warning"]);
  });

  it("flags other internal render broadcasts only for review", () => {
    expect(fileFindings(production, "renamedBroadcast")).toEqual([]);
    const findings = ruleFindings(informative, "renamedBroadcast");
    expect(findings).toMatchObject([{ severity: "warning" }]);
    expect(findings[0].message).toContain("shared owner");
  });

  it("distinguishes the React Compiler diagnostic on a local copy", () => {
    const codes = fileFindings(production, "directCopy").map((item) => item.code);

    expect(codes).toContain("react(set-state-in-effect)");
    expect(codes).toContain(RULE);
  });
});

describe("production lint rejects exact copies", () => {
  it.each<[string, ExactName, number]>([
    ["an expression body", "directCopy", 4],
    ["a block body", "blockBody", 4],
    ["a conditional value", "conditionalValue", 4],
    ["a member dependency read through optional chaining", "memberDependency", 4],
    ["an aliased useEffect import", "aliasedEffect", 4],
    ["React.useEffect through a namespace import", "namespaceEffect", 4],
    ["React.useEffect through a default import", "defaultEffect", 4],
    ["an aliased useState setter with any local name", "aliasedState", 4],
    ["a custom hook", "customHook", 4],
    ["a setter listed in its own effect dependencies", "setterInOwnDependencies", 4],
    ["a component the React Compiler skips", "compilerSkipped", 4],
  ])("rejects %s", (_case, name, line) => {
    expect(reportedLines(production, name)).toEqual([line]);
    expect(severities(production, name)).toEqual(["error"]);
  });

  it("fails the production command on the rule alone", () => {
    const result = productionGate("compilerSkipped");

    expect(result.diagnostics).toMatchObject([
      { code: RULE, severity: "error", filename: fixturePath("compilerSkipped") },
    ]);
    expect(result.diagnostics[0].message).toContain("`setTotal`");
    expect(result.diagnostics[0].message).toContain(`\`${RENDER_TOTAL}\``);
    expect(result.status).toBe(1);
  });

  it("explains the render-time replacement for the named setter", () => {
    const [finding] = ruleFindings(production, "directCopy");
    expect(finding.message).toContain("`setTotal`");
    expect(finding.message).toContain(`\`${RENDER_TOTAL}\``);
  });
});

describe("production lint outside exact copies", () => {
  it("accepts the suggested render-time calculation", () => {
    const result = productionGate("renderTotal");

    expect(result.files).toBe(1);
    expect(result.diagnostics).toEqual([]);
    expect(result.status).toBe(0);
  });

  it.each([...Object.keys(reviewFixtures), ...Object.keys(ignoredFixtures)])(
    "reports no derived-state error for %s",
    (name) => {
      expect(reportedLines(production, name)).toEqual([]);
    },
  );
});

describe("informative lint:effects", () => {
  it.each<[ExactName, number]>([
    ["directCopy", 4],
    ["compilerSkipped", 4],
  ])("warns about the exact copy %s", (name, line) => {
    expect(reportedLines(informative, name)).toEqual([line]);
    expect(severities(informative, name)).toEqual(["warning"]);
    expect(ruleFindings(informative, name)[0].message).toContain(`\`${RENDER_TOTAL}\``);
  });

  it.each<[string, ReviewName, number]>([
    ["a plain guard", "guardedCopy", 4],
    ["a plain guard with an else branch", "guardedElse", 4],
    ["a setter also called by an event", "setterCalledElsewhere", 4],
    ["a setter also called by a callback", "setterInCallback", 4],
    ["several setters", "twoSetters", 5],
    ["a mount snapshot", "mountSnapshot", 4],
    ["a snapshot taken on another trigger", "triggerSnapshot", 4],
    ["a dependency narrower than the read", "narrowerDependency", 4],
    ["a missing dependency list", "noDependencies", 4],
    ["a read of the same state", "selfRead", 4],
    ["a module binding read", "moduleRead", 5],
  ])("warns about %s for review", (_case, name, line) => {
    expect(reportedLines(informative, name)).toEqual([line]);
    expect(severities(informative, name)).toEqual(["warning"]);
    const [finding] = ruleFindings(informative, name);
    expect(finding.message).toContain("may only copy");
    expect(finding.message).toContain("the event that opens it");
  });

  it.each<[string, IgnoredName]>([
    ["a publisher using a non-React effect", "foreignPublisher"],
    ["a local window binding", "localWindow"],
    ["a local CustomEvent constructor", "localEvent"],
    ["another event with similar detail", "externalEvent"],
    ["a static internal notification", "staticNotification"],
    ["an external adapter read", "adapterNotification"],
    ["a cleanup-only event", "cleanupPublication"],
    ["a deferred event", "deferredPublication"],
    ["a local function named useEffect", "shadowedEffect"],
    ["a homonymous useEffect from another module", "homonymousEffect"],
    ["a local function named useState", "shadowedState"],
    ["a setter shadowed inside the effect", "shadowedSetter"],
    ["a setter received as a prop", "propSetter"],
    ["a setter owned by an enclosing component", "outerComponentSetter"],
    ["a setter shared with a child", "sharedSetter"],
    ["an effect returning cleanup", "cleanup"],
    ["a subscription", "subscription"],
    ["a timer callback", "timer"],
    ["a promise callback", "promise"],
    ["an async callback", "asyncEffect"],
    ["a generator callback", "generatorCallback"],
    ["a GPU adapter releasing its resource", "gpuAdapter"],
    ["a functional updater", "functionalUpdater"],
    ["a call in the written value", "callInValue"],
    ["a call in the guard", "callInGuard"],
    ["a delete in the written value", "deleteInValue"],
    ["a setter wrapper", "setterWrapper"],
    ["a non-setter statement", "mixedStatements"],
    ["useLayoutEffect", "layoutEffect"],
    ["a ref read", "refRead"],
    ["a computed ref read", "computedRefRead"],
    ["a global read", "globalRead"],
    ["a setter from another state hook", "storedStateHook"],
    ["a reassigned setter binding", "reassignedSetter"],
    ["a call to the state value", "stateValueCall"],
    ["a literal-only mount flag", "mountFlag"],
  ])("ignores %s", (_case, name) => {
    expect(reportedLines(informative, name)).toEqual([]);
  });

  it("reports only this rule without failing the command", () => {
    expect(informative.diagnostics.filter((diagnostic) => diagnostic.code !== RULE)).toEqual([]);
    expect(informative.status).toBe(0);
  });
});
