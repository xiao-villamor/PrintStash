import { globSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fingerprint, LOADED } from "../../scripts/warm-servers";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";

/**
 * Servers that outlive a change would let a spec pass on code the checkout no longer has.
 */
describe("warm servers", () => {
  const frontend = resolve(import.meta.dirname, "../..");
  let root: string;

  function write(path: string, text: string) {
    const target = join(root, "frontend", path);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, text);
  }

  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), "warm-servers-"));
    write("../backend/app/value.py", "one");
    write("vite.config.ts", "one");
    write("src/main.tsx", "one");
  });

  afterEach(() => {
    rmSync(root, { recursive: true, force: true });
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it.each(["../backend/app/value.py", "../backend/app/api/new.py", "vite.config.ts"])(
    "are replaced after a change to %s",
    (path) => {
      const before = fingerprint(join(root, "frontend"));
      write(path, "another");

      expect(fingerprint(join(root, "frontend"))).not.toBe(before);
    },
  );

  it.each(["src/main.tsx", "../backend/app/__pycache__/value.pyc"])(
    "stay after a change to %s",
    (path) => {
      const before = fingerprint(join(root, "frontend"));
      write(path, "another");

      expect(fingerprint(join(root, "frontend"))).toBe(before);
    },
  );

  it.each(LOADED)("watch %s, which exists", (pattern) => {
    expect(globSync(pattern, { cwd: frontend })).not.toEqual([]);
  });

  it("are the ones the suite starts by itself without them", async () => {
    const load = async () => (await import("../../playwright.real.config")).default.webServer;
    vi.stubEnv("PLAYWRIGHT_REAL_WARM", "");
    const own = await load();
    vi.resetModules();
    vi.stubEnv("PLAYWRIGHT_REAL_WARM", "1");

    expect(own).toHaveLength(3);
    expect(await load()).toEqual([]);
  });
});
