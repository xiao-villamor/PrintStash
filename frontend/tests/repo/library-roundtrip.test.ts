/** The Library command must fail safely without replaying private Playwright output. */
// @vitest-environment node
import { spawnSync } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:net";
import { describe, expect, it } from "vitest";
import { diagnosis } from "../../scripts/library-roundtrip";

describe("Library roundtrip command", () => {
  it("refuses an occupied port", async () => {
    const owner = createServer().listen(0, "127.0.0.1");
    await once(owner, "listening");
    try {
      const address = owner.address();
      // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Node returns a string for named pipes. Only TCP addresses have a port.
      if (!address || typeof address === "string") throw new Error("Missing test port");
      const result = spawnSync(process.execPath, ["scripts/library-roundtrip.ts"], {
        encoding: "utf8",
        env: { ...process.env, PLAYWRIGHT_REAL_API_PORT: String(address.port) },
      });
      expect(result.status).toBe(1);
      expect(result.stderr).toContain("port in use");
      expect(owner.address()).toEqual(address);
    } finally {
      owner.close();
    }
  });

  it.each([
    ["rejects an empty selection", "No tests found", "no tests selected"],
    ["reports absent fixture data", "Missing Library fixture data", "missing Library fixture data"],
    [
      "reports backend unavailability",
      "Process from config.webServer exited early",
      "backend or web server unavailable",
    ],
    ["reports a dropped connection", "ECONNREFUSED", "backend or web server unavailable"],
  ])("%s", (_name, message, expected) => {
    expect(diagnosis(`${message} private payload`)).toBe(expected);
  });

  it("reports the first failed step", () => {
    const error = {
      message: "private payload",
      location: { file: "test.ts", line: 42, column: 1 },
    };
    expect(
      diagnosis("teardown failure", [
        { title: "open Model", duration: 1, error },
        { title: "remove fixtures", duration: 1, error },
      ]),
    ).toBe("open Model (line 42)");
  });
});
