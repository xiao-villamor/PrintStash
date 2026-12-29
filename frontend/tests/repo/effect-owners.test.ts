/**
 * Three effects that were copied from screen to screen now have one owner each:
 * a value the parent needs, a store read into state, and the session listener.
 * Every fixture is linted by the installed Oxlint through the shipped config,
 * so removing a rule from it fails here.
 */
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

const FRONTEND_ROOT = resolve(__dirname, "../..");
const OXLINT = join(FRONTEND_ROOT, "node_modules/.bin/oxlint");
const CONFIG = join(FRONTEND_ROOT, ".oxlintrc.json");

const PARENT = "no-effect-parent-notice";
const STORE = "no-effect-store-copy";
const SESSION = "no-effect-session-listener";

const rejected = {
  optionalNotice: [
    PARENT,
    `import { useEffect } from "react";
export function Panel({ showing, onFallbackChange }: { showing: boolean; onFallbackChange?: (value: boolean) => void }) {
  useEffect(() => onFallbackChange?.(showing), [onFallbackChange, showing]);
  return null;
}`,
  ],
  guardedNotice: [
    PARENT,
    `import { useEffect } from "react";
export function Panel({ ready, onReady }: { ready: boolean; onReady: (value: boolean) => void }) {
  useEffect(() => {
    if (!ready) return;
    onReady(ready);
  }, [ready, onReady]);
  return null;
}`,
  ],
  propsNotice: [
    PARENT,
    `import * as React from "react";
export function Panel(props: { size: number; onSize: (value: number) => void }) {
  React.useEffect(() => { props.onSize(props.size); });
  return null;
}`,
  ],
  storeCopy: [
    STORE,
    `import { useEffect, useState } from "react";
import { listTasks, subscribeTasks } from "@/lib/task-center";
export function useCount() {
  const [tasks, setTasks] = useState(() => listTasks());
  useEffect(() => subscribeTasks(() => setTasks(listTasks())), []);
  return tasks.length;
}`,
  ],
  namedStoreCopy: [
    STORE,
    `import { useEffect, useState } from "react";
import { listTasks, subscribeTasks, type TaskItem } from "@/lib/task-center";
export function useTask(id: string) {
  const [task, setTask] = useState<TaskItem>();
  useEffect(() => {
    const update = () => setTask(listTasks().find((item) => item.id === id));
    update();
    return subscribeTasks(update);
  }, [id]);
  return task;
}`,
  ],
  sessionListener: [
    SESSION,
    `import { useEffect, useState } from "react";
import { onAuthChange } from "@/lib/auth-store";
export function useDraft() {
  const [draft, setDraft] = useState("");
  useEffect(() => onAuthChange(() => setDraft("")), []);
  return draft;
}`,
  ],
  nestedSessionListener: [
    SESSION,
    `import { useLayoutEffect } from "react";
import { onAuthChange as onSession } from "@/lib/auth-store";
export function useAbort(abort: () => void) {
  useLayoutEffect(() => {
    const release = onSession(abort);
    return () => release();
  }, [abort]);
}`,
  ],
} as const;

const accepted = {
  noticeFromEvent: `
export function Panel({ onSize }: { onSize: (value: number) => void }) {
  return <button onClick={() => onSize(2)}>Two</button>;
}`,
  noticeWithCleanup: `import { useEffect } from "react";
export function Panel({ target, onReveal }: { target: number; onReveal: (value: number | null) => void }) {
  useEffect(() => {
    onReveal(target);
    return () => onReveal(null);
  }, [target, onReveal]);
  return null;
}`,
  outsideWork: `import { useEffect } from "react";
export function Panel({ title, onShown }: { title: string; onShown: (value: string) => void }) {
  useEffect(() => {
    document.title = title;
    onShown(title);
  }, [title, onShown]);
  return null;
}`,
  layoutMeasure: `import { useLayoutEffect } from "react";
export function Panel({ size, onSize }: { size: number; onSize: (value: number) => void }) {
  useLayoutEffect(() => onSize(size), [size, onSize]);
  return null;
}`,
  storeRead: `import { useSyncExternalStore } from "react";
import { listTasks, subscribeTasks } from "@/lib/task-center";
export function useCount() {
  return useSyncExternalStore(subscribeTasks, listTasks).length;
}`,
  storeEvent: `import { useEffect, useState } from "react";
import { subscribeArchiveReviewRequests } from "@/lib/archive-review-events";
export function useOpen() {
  const [open, setOpen] = useState(true);
  useEffect(() => subscribeArchiveReviewRequests(() => setOpen(false)), []);
  return open;
}`,
  sessionStore: `import { useSyncExternalStore } from "react";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
export function useSession() {
  return useSyncExternalStore(onAuthChange, getSessionVersion);
}`,
  moduleListener: `import { onAuthChange } from "@/lib/auth-store";
const drafts = new Map<string, string>();
onAuthChange(() => drafts.clear());
export const draftOf = (key: string) => drafts.get(key);`,
} as const;

interface Diagnostic {
  code: string;
  filename: string;
}

let directory = "";
let findings: Diagnostic[] = [];

function rulesFor(name: string) {
  return findings
    .filter((finding) => finding.filename.endsWith(`/${name}.tsx`))
    .map((finding) => finding.code)
    .filter((code) => /no-effect-(parent|store|session)/.test(code));
}

beforeAll(() => {
  directory = mkdtempSync(join(tmpdir(), "effect-owners-"));
  const sources = [
    ...Object.entries(rejected).map(([name, [, source]]) => [name, source] as const),
    ...Object.entries(accepted),
  ];
  const files = sources.map(([name, source]) => {
    const file = join(directory, `${name}.tsx`);
    writeFileSync(file, source);
    return file;
  });
  const run = spawnSync(OXLINT, ["-c", CONFIG, "-f", "json", ...files], {
    cwd: FRONTEND_ROOT,
    encoding: "utf8",
  });
  const report: { number_of_files: number; diagnostics: Diagnostic[] } = JSON.parse(run.stdout);
  if (report.number_of_files !== files.length) throw new Error("Oxlint skipped a fixture");
  findings = report.diagnostics;
});

afterAll(() => rmSync(directory, { recursive: true, force: true }));

describe("effects with a shared owner", () => {
  it.each(Object.entries(rejected).map(([name, [rule]]) => [name, rule] as const))(
    "rejects %s",
    (name, rule) => {
      expect(rulesFor(name)).toEqual([`anti-slop(${rule})`]);
    },
  );

  it.each(Object.keys(accepted))("accepts %s", (name) => {
    expect(rulesFor(name)).toEqual([]);
  });
});
