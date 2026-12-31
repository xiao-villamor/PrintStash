import {
  existsSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmdirSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { dirname, join } from "node:path";
import { homesRunning } from "../harness/processes.ts";

const MARK = ".explorer";

type Owner = { pid: number; started: string };

function startOf(pid: number): string | null {
  try {
    const stat = readFileSync(`/proc/${pid}/stat`, "utf8");
    return stat.slice(stat.lastIndexOf(")") + 2).split(" ")[19];
  } catch {
    return null;
  }
}

function ownerOf(place: string): Owner | null {
  try {
    const { pid, started } = JSON.parse(readFileSync(join(place, MARK), "utf8"));
    return Number.isInteger(pid) && started ? { pid, started } : null;
  } catch {
    return null;
  }
}

/** Make a directory for the installations of this process, and write down whose it is. */
export function claimPlace(out: string, pid = process.pid): string {
  const place = mkdtempSync(join(out, "installation-"));
  writeFileSync(join(place, MARK), JSON.stringify({ pid, started: startOf(pid) ?? "over" }));
  return place;
}

/** Remove a directory that `claimPlace` made, unless an installation is still in it. */
export function releasePlace(place: string): void {
  if (readdirSync(place).some((name) => name !== MARK)) return;
  rmSync(join(place, MARK), { force: true });
  rmdirSync(place);
}

/** The installations that a run could not remove, because it was killed. */
export type Leftover = { place: string; pid: number; homes: string[] };

/**
 * What earlier runs left in `out`, or running anywhere on this computer.
 *
 * Only a run whose own process is over is named. A directory without a readable owner may
 * belong to a run that has just begun, or to another tool, so it is not. Nothing is removed.
 */
export function leftoversOf(out: string): Leftover[] {
  const here = existsSync(out)
    ? readdirSync(out)
        .filter((name) => name.startsWith("installation-"))
        .map((name) => join(out, name))
    : [];
  const running = homesRunning();
  return [...new Set([...here, ...running.map(dirname)])].flatMap((place): Leftover[] => {
    const owner = ownerOf(place);
    if (!owner || startOf(owner.pid) === owner.started) return [];
    const stored = readdirSync(place, { withFileTypes: true })
      .filter((entry) => entry.isDirectory())
      .map(({ name }) => join(place, name));
    const homes = [...new Set([...stored, ...running.filter((home) => dirname(home) === place)])];
    return homes.length ? [{ place, pid: owner.pid, homes }] : [];
  });
}

/** What to tell about a leftover: whose it was and the commands that remove it. */
export const describeLeftover = ({ place, pid, homes }: Leftover): string =>
  [
    `Left by run ${pid}, which was killed. Nothing of it was removed. To do so, from frontend/:`,
    ...homes.map((home) => `  pnpm harness clean ${JSON.stringify(home)}`),
    `  rm -r ${JSON.stringify(place)}`,
  ].join("\n");
