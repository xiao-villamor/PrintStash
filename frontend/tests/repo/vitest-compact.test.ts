/** Compact Vitest output must keep failures visible and preserve the runner's result. */
import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";

const notice = "Not implemented: Window's scrollTo() method\n";
const roots: string[] = [];

function command(source: string) {
  const root = mkdtempSync(join(tmpdir(), "printstash-compact-"));
  roots.push(root);
  mkdirSync(join(root, "scripts"));
  mkdirSync(join(root, "node_modules/vitest"), { recursive: true });
  const script = join(root, "scripts/vitest-compact.mjs");
  copyFileSync("scripts/vitest-compact.mjs", script);
  writeFileSync(join(root, "node_modules/vitest/vitest.mjs"), source);
  return script;
}

afterEach(() => {
  for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true });
});

describe("vitest-compact", () => {
  it("counts only complete notices across writes", () => {
    const script = command(`
      const notice = ${JSON.stringify(notice)};
      process.stderr.write(notice.slice(0, 10));
      process.stderr.write(notice.slice(10) + "Error: first\\n" + notice + notice + "Error: last");
      process.stdout.write(notice.repeat(2));
      process.exitCode = 17;
    `);

    const result = spawnSync(process.execPath, [script], { encoding: "utf8" });

    expect(result.stdout).toBe(notice.repeat(2));
    expect(result.stderr).toBe(
      notice +
        "Error: first\nError: last\n[jsdom] Window.scrollTo: 3 notices total (2 repeats grouped)\n",
    );
    expect(result.status).toBe(17);
  });

  it("passes literal selectors to Vitest", () => {
    const script = command("console.log(JSON.stringify(process.argv.slice(2)))");
    const args = ["-t", "name $(echo expanded) ; *", "--maxWorkers=2"];

    const result = spawnSync(process.execPath, [script, ...args], { encoding: "utf8" });

    expect(result.stdout).toBe(JSON.stringify(["run", ...args]) + "\n");
    expect(result.status).toBe(0);
  });

  it.each([
    { label: "empty", input: "" },
    { label: "single", input: notice },
  ])("leaves $label output intact", ({ input }) => {
    const script = command(`process.stderr.write(${JSON.stringify(input)})`);

    const result = spawnSync(process.execPath, [script], { encoding: "utf8" });

    expect(result.stderr).toBe(input);
    expect(result.status).toBe(0);
  });

  it("preserves unrelated diagnostics", () => {
    const input =
      notice +
      "Error: " +
      notice +
      notice.replace("To", "By") +
      notice.replace("'", "’") +
      notice.trimEnd() +
      ": failed\n" +
      "⚠".repeat(50000) +
      notice +
      notice.trimEnd();
    const script = command(`process.stderr.write(${JSON.stringify(input)})`);

    const result = spawnSync(process.execPath, [script], { encoding: "utf8" });

    expect(result.stderr).toBe(input);
    expect(result.status).toBe(0);
  });

  it("mirrors child termination", () => {
    const script = command('process.kill(process.pid, "SIGTERM")');

    const result = spawnSync(process.execPath, [script]);

    expect(result.signal).toBe("SIGTERM");
    expect(result.status).toBeNull();
  });

  it("forwards cancellation", async () => {
    const script = command(`
      process.on("SIGINT", () => process.exit(23));
      process.stdout.write("ready");
      setTimeout(() => process.exit(1), 3000);
    `);
    const child = spawn(process.execPath, [script]);
    const closed = once(child, "close");

    await once(child.stdout, "data");
    child.kill("SIGINT");

    expect(await closed).toEqual([23, null]);
  });
});
