/** A seed must remain replayable and unrelated failures must not produce a proposal. */
// @vitest-environment node
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import {
  chmodSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  BROWSER_CLOSED,
  CHECKS,
  classify,
  confirmDefect,
  INCONCLUSIVE,
  journey,
  parseSeed,
  printJourney,
  requireRunningServices,
  SERVICES_DOWN,
  type ExplorationReport,
  type Outcome,
} from "../../scripts/library-journey";

describe("Library exploration", () => {
  it.each(["", "-1", "1.5", "00", "1e6", "4294967296", "1\n"])(
    "rejects invalid seed %j",
    (value) => {
      expect(() => parseSeed(value)).toThrow("unsigned 32-bit seed");
    },
  );
  it.each([0, 4294967295])("accepts boundary %i", (seed) => {
    expect(parseSeed(String(seed))).toBe(seed);
  });
  it("replays the same history with the same network delay", () => {
    expect(journey(158, false)).toEqual({
      delay: 160,
      actions: [
        "history-root",
        "reload-root",
        "link",
        "cancel",
        "reload",
        "reload",
        "back",
        "forward",
      ],
    });
  });
  it("removes unrelated history while keeping the original latency", () => {
    expect(journey(158, true)).toEqual({ delay: 160, actions: ["link", "cancel", "reload"] });
  });
  it("requires three fresh reproductions", async () => {
    let calls = 0;
    expect(
      await confirmDefect("reopened", ["link", "cancel", "reload"], async () => {
        calls++;
        return { outcome: "reopened", path: ["link", "cancel", "reload"] };
      }),
    ).toEqual(["link", "cancel", "reload"]);
    expect(calls).toBe(3);
  });
  it.each<Outcome>(["unclassified", "server-unavailable", "reselected", "passed"])(
    "stops on an inconsistent result of %s",
    async (result) => {
      let calls = 0;
      expect(
        await confirmDefect("reopened", ["reload"], async () => ({
          outcome: ++calls === 1 ? "reopened" : result,
          path: ["reload"],
        })),
      ).toBeNull();
      expect(calls).toBe(2);
    },
  );
});

describe("Print preparation exploration", () => {
  const seeds = Array.from({ length: 256 }, (_, seed) => seed);

  it("rejects a matching check reached at different actions", async () => {
    const actions = ["open", "choose-b-plate-2", "refresh"];
    let calls = 0;
    const path = await confirmDefect("reselected", actions, async () => ({
      outcome: "reselected",
      path: ++calls === 1 ? actions : actions.slice(0, 2),
    }));
    expect(path).toBeNull();
    expect(calls).toBe(2);
  });
  it("only retains a known prefix of the generated actions", async () => {
    const actions = ["open", "choose-b-plate-2", "refresh"];
    const replay = (path: string[]) =>
      confirmDefect("reselected", actions, async () => ({ outcome: "reselected", path }));
    expect(await replay(actions.slice(0, 2))).toEqual(actions.slice(0, 2));
    expect(await replay(["open", "unexpected title"])).toBeNull();
    expect(await replay([])).toBeNull();
  });
  it("replays the same print sequence with the same network delay", () => {
    expect(printJourney(7, false)).toEqual({
      delay: 60,
      actions: [
        "open",
        "choose-b-plate-2",
        "refresh",
        "replace-a",
        "refresh",
        "cancel-escape",
        "open",
        "choose-b-plate-1",
        "refresh",
        "send-double-enter",
      ],
    });
  });
  it("removes the optional refreshes while keeping the original latency", () => {
    expect(printJourney(7, true)).toEqual({
      delay: 60,
      actions: [
        "open",
        "choose-b-plate-2",
        "refresh",
        "replace-a",
        "cancel-escape",
        "open",
        "choose-b-plate-1",
        "send-double-enter",
      ],
    });
  });
  it("shares every required choice between both forms of a seed", () => {
    for (const seed of seeds) {
      const full = printJourney(seed, false);
      const minimal = printJourney(seed, true);
      expect(minimal.delay).toBe(full.delay);
      let from = 0;
      for (const action of minimal.actions.toReversed()) {
        const found = full.actions.toReversed().indexOf(action, from);
        expect(found, `seed ${seed}: ${action}`).toBeGreaterThanOrEqual(from);
        from = found + 1;
      }
    }
  });
  it("cancels every opening before the only send", () => {
    for (const seed of seeds) {
      const { actions } = printJourney(seed, false);
      const openings = actions.filter((action) => action === "open").length;
      const cancels = actions.filter((action) => action.startsWith("cancel-")).length;
      expect(cancels).toBe(openings - 1);
      expect(actions.findIndex((action) => action.startsWith("send-"))).toBe(actions.length - 1);
    }
  });
  it("never chooses a withdrawn revision", () => {
    for (const seed of seeds) {
      const { actions } = printJourney(seed, false);
      const gone = actions.findIndex((action) => action === "withdraw-b" || action === "replace-b");
      if (gone < 0) continue;
      expect(actions.slice(gone).some((action) => action.startsWith("choose-b"))).toBe(false);
    }
  });
  it("reaches every action within the first seeds", () => {
    const reached = new Set(
      seeds.slice(0, 32).flatMap((seed) => printJourney(seed, false).actions),
    );
    expect([...reached].sort()).toEqual([
      "cancel-button",
      "cancel-escape",
      "choose-b-plate-1",
      "choose-b-plate-2",
      "open",
      "refresh",
      "replace-a",
      "replace-b",
      "send-double-click",
      "send-double-enter",
      "send-same-tick",
      "withdraw-b",
    ]);
  });
});

type Step = { title: string; error?: unknown; steps?: Step[] };
type Result = { status: string; errors: { message?: string }[]; steps: Step[] };
const failure = { message: "expected" };
function report(result: Result | null, errors: { message?: string }[] = []): ExplorationReport {
  const passed = result?.status === "passed";
  return {
    errors,
    stats: { expected: Number(passed), unexpected: Number(!passed) },
    suites: result
      ? [{ specs: [], suites: [{ specs: [{ tests: [{ results: [result] }] }] }] }]
      : [],
  };
}
function failedAt(check: string, ...others: { message?: string }[]) {
  return report({
    status: "failed",
    errors: [failure, ...others],
    steps: [
      { title: "open" },
      { title: "refresh", error: failure, steps: [{ title: check, error: failure }] },
    ],
  });
}
function failedWith(message: string) {
  return report({ status: "failed", errors: [{ message }], steps: [] });
}
const PRIVATE = "/home/someone/private Bearer private-token";
const MISSING_BROWSER = `Error: browserType.launch: Executable doesn't exist at ${PRIVATE}/chrome`;

describe("A failed journey", () => {
  const open = { isConnected: () => true };
  const answering = async () => true;

  it("stays a product failure while everything answers", async () => {
    await expect(requireRunningServices(open, [answering, answering])).resolves.toBeUndefined();
  });
  it.each([
    ["refuses the connection", () => Promise.reject(new Error("ECONNREFUSED"))],
    ["answers with an error", async () => false],
  ])("blames a service that %s", async (_reason, stopped) => {
    await expect(requireRunningServices(open, [stopped, answering])).rejects.toThrow(SERVICES_DOWN);
    await expect(requireRunningServices(open, [answering, stopped])).rejects.toThrow(SERVICES_DOWN);
  });
  it("blames a browser that closed", async () => {
    const closed = { isConnected: () => false };
    await expect(requireRunningServices(closed, [answering])).rejects.toThrow(BROWSER_CLOSED);
  });
});

describe("Exploration outcome", () => {
  it.each(Object.entries(CHECKS))("names the defect behind %s", (check, defect) => {
    expect(classify(1, failedAt(check))).toEqual({
      outcome: defect,
      path: ["open", "refresh"],
    });
  });
  it("blames the server when a service stops answering during a product check", () => {
    const stopped = failedAt("Check chosen revision", { message: `Error: ${SERVICES_DOWN}` });
    expect(classify(1, stopped).outcome).toBe("server-unavailable");
  });
  it("blames the browser when it closes during a product check", () => {
    const closed = failedAt("Check chosen revision", { message: `Error: ${BROWSER_CLOSED}` });
    expect(classify(1, closed).outcome).toBe("browser-closed");
  });
  it.each([
    "Error: Process from config.webServer was not able to start. Exit code: 1",
    "Error: Timed out waiting 240000ms from config.webServer.",
    "Timed out waiting 180s for the plugin setup to run",
  ])("blames the server when it never starts: %s", (message) => {
    expect(classify(1, report(null, [{ message }])).outcome).toBe("server-unavailable");
  });
  it("blames the browser when its executable is absent", () => {
    expect(classify(1, failedWith(MISSING_BROWSER)).outcome).toBe("browser-missing");
  });
  it("does not blame the browser when a present executable fails to launch", () => {
    const crashed = failedWith("Error: browserType.launch: Target page has been closed");
    expect(classify(1, crashed).outcome).toBe("unclassified");
  });
  it("does not guess a cause when no test could run", () => {
    expect(classify(1, report(null, [failure])).outcome).toBe("unclassified");
    expect(classify(1, report(null)).outcome).toBe("unclassified");
  });
  it("does not name a defect for a failure outside a product check", () => {
    expect(classify(1, failedAt("Upload fixture")).outcome).toBe("unclassified");
  });
  it("does not name a defect for an interrupted check", () => {
    const interrupted = report({
      status: "timedOut",
      errors: [failure],
      steps: [{ title: "Check chosen revision", error: failure }],
    });
    expect(classify(1, interrupted).outcome).toBe("unclassified");
  });
  it("passes only a completed run", () => {
    const passed = report({ status: "passed", errors: [], steps: [{ title: "open" }] });
    expect(classify(0, passed)).toEqual({ outcome: "passed", path: ["open"] });
    expect(classify(1, passed).outcome).toBe("unclassified");
  });
});

describe("Exploration command", () => {
  let checkout: string;
  let temporary: string;

  beforeEach(() => {
    checkout = realpathSync(mkdtempSync(join(tmpdir(), "explore-command-")));
    temporary = join(checkout, "tmp");
    const frontend = join(checkout, "frontend");
    mkdirSync(join(frontend, "scripts"), { recursive: true });
    mkdirSync(temporary);
    mkdirSync(join(checkout, "bin"));
    for (const file of ["library-explore.ts", "library-journey.ts"])
      cpSync(join("scripts", file), join(frontend, "scripts", file));
    writeFileSync(join(frontend, "package.json"), '{"type":"module"}');
    symlinkSync(realpathSync("node_modules"), join(frontend, "node_modules"));
    const git = (...args: string[]) =>
      execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], {
        cwd: checkout,
        stdio: "ignore",
      });
    git("init");
    git("add", "frontend/scripts", "frontend/package.json");
    git("commit", "--no-verify", "-m", "checkout");
    writeFileSync(join(checkout, ".git/info/exclude"), "node_modules\n");
  });
  afterEach(() => rmSync(checkout, { recursive: true, force: true }));

  type Sandbox = { isolated: boolean; code: number; report?: ExplorationReport };

  function prepare(sandbox: Sandbox, before = "") {
    const recorded = join(checkout, "recorded.json");
    if (sandbox.report) writeFileSync(recorded, JSON.stringify(sandbox.report));
    const links = sandbox.isolated ? "echo lo" : "echo lo; echo eth0";
    const tools = {
      ip: `[ "$1" = link ] || { ${links}; }`,
      journey: `printf %s "$LD_LIBRARY_PATH" > '${join(checkout, "libraries")}'
${sandbox.report ? `cp '${recorded}' "$PLAYWRIGHT_JSON_OUTPUT_FILE"` : ""}
exit ${sandbox.code}`,
      unshare: `echo '${PRIVATE}'; echo '${PRIVATE}' >&2
${before}
while [ "$1" != -ec ]; do shift; done
exec bash -ec "$2" playwright journey`,
    };
    for (const [name, script] of Object.entries(tools)) {
      const file = join(checkout, "bin", name);
      writeFileSync(file, `#!/bin/sh\n${script}\n`);
      chmodSync(file, 0o755);
    }
    return {
      args: [join(checkout, "frontend/scripts/library-explore.ts"), "print", "5"],
      env: {
        PATH: `${join(checkout, "bin")}:${process.env.PATH}`,
        HOME: checkout,
        TMPDIR: temporary,
        LD_LIBRARY_PATH: "/opt/chromium-libraries",
      },
    };
  }
  function explore(sandbox: Sandbox) {
    const { args, env } = prepare(sandbox);
    const { status, stdout, stderr } = spawnSync(process.execPath, args, {
      encoding: "utf8",
      env,
    });
    return { status, stdout, stderr };
  }

  it.each([
    {
      cause: "browser-missing",
      sandbox: { isolated: true, code: 1, report: failedWith(MISSING_BROWSER) },
    },
    { cause: "isolation-unavailable", sandbox: { isolated: false, code: 1 } },
    {
      cause: "server-unavailable",
      sandbox: {
        isolated: true,
        code: 1,
        report: report(null, [{ message: `Process from config.webServer ${PRIVATE}` }]),
      },
    },
    {
      cause: "unclassified",
      sandbox: { isolated: true, code: 1, report: failedWith(PRIVATE) },
    },
    { cause: "unclassified", sandbox: { isolated: true, code: 1 } },
  ] as const)("explains $cause without a proposal", ({ cause, sandbox }) => {
    const { status, stdout, stderr } = explore(sandbox);
    expect(status).toBe(2);
    expect(stdout).toMatch(/^Print preparation seed 5, 0 ms, open → .*send-double-click\n$/);
    expect(stderr).toBe(
      `Print preparation exploration INCONCLUSIVE (${cause}). No proposal.\n${INCONCLUSIVE[cause]}\n`,
    );
    expect(existsSync(join(checkout, "reports"))).toBe(false);
    expect(readdirSync(temporary)).toEqual([]);
  });
  it.each(["SIGINT", "SIGTERM"] as const)("stops its sandbox on %s", async (signal) => {
    const started = join(checkout, "started");
    const { args, env } = prepare(
      { isolated: true, code: 0 },
      `echo $$ > '${started}.part'; mv '${started}.part' '${started}'; exec sleep 60`,
    );
    const runner = spawn(process.execPath, args, { env, stdio: ["ignore", "ignore", "pipe"] });
    let stderr = "";
    runner.stderr.setEncoding("utf8").on("data", (text: string) => (stderr += text));
    const closed = once(runner, "close");
    await vi.waitFor(() => expect(existsSync(started)).toBe(true), { timeout: 10_000 });
    const sandbox = Number(readFileSync(started, "utf8"));
    runner.kill(signal);

    expect(await closed).toEqual([2, null]);
    expect(stderr).toBe(
      `Print preparation exploration INCONCLUSIVE (interrupted). No proposal.\n${INCONCLUSIVE.interrupted}\n`,
    );
    expect(() => process.kill(sandbox, 0)).toThrow("ESRCH");
    expect(readdirSync(temporary)).toEqual([]);
  });
  it("still drafts a defect that every replay confirms", () => {
    const defect = report({
      status: "failed",
      errors: [failure],
      steps: [
        { title: "open" },
        {
          title: "choose-b-plate-2",
          error: failure,
          steps: [{ title: "Check chosen revision", error: failure }],
        },
      ],
    });
    const { status, stderr } = explore({ isolated: true, code: 1, report: defect });
    expect(status).toBe(1);
    expect(stderr).toMatch(/^Confirmed minimal reproduction\. Local draft: /);
    expect(readdirSync(join(checkout, "reports/library-exploration"))).toEqual([
      expect.stringMatching(/^reselected-print-[0-9a-f]{40}\.md$/),
    ]);
  });
  it("reports a completed run", () => {
    const passed = report({ status: "passed", errors: [], steps: [{ title: "open" }] });
    expect(explore({ isolated: true, code: 0, report: passed })).toMatchObject({
      status: 0,
      stderr: "",
    });
    expect(readdirSync(temporary)).toEqual([]);
  });
  it("passes on where the browser finds its libraries", () => {
    explore({ isolated: true, code: 1 });
    expect(readFileSync(join(checkout, "libraries"), "utf8")).toBe("/opt/chromium-libraries");
  });
  it.each(Object.entries(INCONCLUSIVE))("keeps the %s message short", (_cause, message) => {
    expect(message.length).toBeLessThanOrEqual(160);
    expect(message.match(/Check: /g)).toHaveLength(1);
  });
});
