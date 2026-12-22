import { readFileSync, readdirSync, readlinkSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";

/** Every process of an installation inherits its home and its service from here. */
export const HOME_VARIABLE = "PRINTSTASH_INSTALLATION";
export const SERVICE_VARIABLE = "PRINTSTASH_INSTALLATION_SERVICE";

export type Process = {
  pid: number;
  service: string;
  root: boolean;
};

const END_TIMEOUT_MS = 15_000;
const EXEC_TIMEOUT_MS = 1_000;
const pause = new Int32Array(new SharedArrayBuffer(4));

function readable<T>(read: () => T): T | null {
  try {
    return read();
  } catch {
    return null;
  }
}

function environment(pid: number): string {
  const read = (name: string) => readable(() => readFileSync(`/proc/${pid}/${name}`, "utf8")) ?? "";
  const deadline = Date.now() + EXEC_TIMEOUT_MS;
  for (;;) {
    const text = read("environ");
    if (text) return text;
    const program = readable(() => readlinkSync(`/proc/${pid}/exe`));
    if (read("cmdline") || !program || Date.now() > deadline) return read("environ");
    Atomics.wait(pause, 0, 0, 1);
  }
}

function entries(pid: number) {
  const text = environment(pid);
  return new Map(
    text.split("\0").map((entry): [string, string] => {
      const at = entry.indexOf("=");
      return [entry.slice(0, at), entry.slice(at + 1)];
    }),
  );
}

function ended(pid: number, state: string): boolean {
  if (state !== "Z" && state !== "X") return false;
  return (readable(() => readdirSync(`/proc/${pid}/task`)) ?? []).length <= 1;
}

function statusOf(pid: number) {
  const stat = readable(() => readFileSync(`/proc/${pid}/stat`, "utf8"));
  if (!stat) return null;
  const [state, parent] = stat.slice(stat.lastIndexOf(")") + 2).split(" ");
  return ended(pid, state) ? null : { parent: Number(parent) };
}

/**
 * The living processes of the installation at `home`, found from the running system.
 * A record of pids would miss what a crash left behind and could name a reused pid.
 * Descendants count even when a worker starts with an environment of its own, and so
 * does a killed server until its last thread has released its sockets and files.
 * A process has neither arguments nor environment for an instant while it replaces its
 * program, so one like that is read again.
 */
export function processesOf(home: string): Process[] {
  const parents = new Map<number, number>();
  for (const name of readdirSync("/proc")) {
    const pid = Number(name);
    if (!Number.isInteger(pid)) continue;
    const status = statusOf(pid);
    if (status) parents.set(pid, status.parent);
  }
  const services = new Map<number, string>();
  for (const pid of parents.keys()) {
    const environment = entries(pid);
    const service = environment.get(SERVICE_VARIABLE);
    if (service && environment.get(HOME_VARIABLE) === home) services.set(pid, service);
  }
  for (let found = -1; found !== services.size;) {
    found = services.size;
    for (const [pid, parent] of parents) {
      const service = services.get(parent);
      if (service && !services.has(pid)) services.set(pid, service);
    }
  }
  return [...services].map(([pid, service]) => ({
    pid,
    service,
    root: !services.has(parents.get(pid) ?? 0),
  }));
}

/** The socket listening on a loopback port, or null when the port is free. */
export function listener(port: number): string | null {
  const local = `0100007F:${port.toString(16).toUpperCase().padStart(4, "0")}`;
  for (const line of readFileSync("/proc/net/tcp", "utf8").split("\n").slice(1)) {
    const [, address, , state, , , , , , inode] = line.trim().split(/\s+/);
    if (address === local && state === "0A") return `socket:[${inode}]`;
  }
  return null;
}

export function holds({ pid }: Process, socket: string): boolean {
  const descriptors = readable(() => readdirSync(`/proc/${pid}/fd`)) ?? [];
  return descriptors.some(
    (descriptor) => readable(() => readlinkSync(`/proc/${pid}/fd/${descriptor}`)) === socket,
  );
}

export function signalTo(pid: number, name: NodeJS.Signals) {
  try {
    process.kill(pid, name);
  } catch (error) {
    if (!(error instanceof Error && "code" in error && error.code === "ESRCH")) throw error;
  }
}

/** Repeat `step` until no process of `home` remains except those `kept` accepts. */
export async function untilGone(
  home: string,
  {
    kept = () => false,
    step,
  }: { kept?: (found: Process) => boolean; step?: (found: Process) => void },
): Promise<void> {
  const deadline = Date.now() + END_TIMEOUT_MS;
  const seen = new Map<number, Process>();
  for (;;) {
    const found = processesOf(home).filter((candidate) => !kept(candidate));
    for (const one of found) seen.set(one.pid, one);
    const remaining = [...seen.values()].filter(({ pid }) => statusOf(pid));
    if (!remaining.length) return;
    if (Date.now() > deadline)
      throw new Error(
        `Still running in ${home}: ${remaining.map(({ pid, service }) => `${service} ${pid}`).join(", ")}`,
      );
    if (step) found.forEach(step);
    await delay(10);
  }
}

export function killAll(home: string): Promise<void> {
  return untilGone(home, { step: (found) => signalTo(found.pid, "SIGKILL") });
}
