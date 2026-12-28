/**
 * The observer reads printers and prints from the product and from the machines themselves. What
 * it does not know must stop it: a state that is taken for a good one hides a wrong print.
 */
// @vitest-environment node
import { createServer, type Server } from "node:http";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ReadFailed } from "../e2e-real/observer/session";
import type { StoredModel } from "../e2e-real/observer/judge";
import {
  givenName,
  sentName,
  readWorkshop,
  withDigests,
  withFilament,
} from "../e2e-real/observer/workshop-api";

const DIGEST = `0123456789ab${"c".repeat(52)}`;
const REMOTE = "wedge__vault-f7-0123456789ab.gcode";
const run = { job_id: "00000A", print_duration: 540, total_duration: 600, filament_used: 1000 };
const printer = (id: number, name: string) => ({
  id,
  name,
  status: "printing",
  drain_mode: id === 2,
  operator_release_required: id === 2,
});
const print = {
  id: 5,
  printer_id: 1,
  file_id: 7,
  remote_filename: REMOTE,
  state: "printing",
  source: "vault",
  retryable: false,
  priority: "normal",
  operator_gate_state: "not_required",
  actual_duration_s: null,
  provider_job_id: "00000A",
  error: null,
  started_at: null,
};

const model: StoredModel = {
  id: 1,
  name: "wedge",
  description: "",
  tags: [],
  collection: null,
  favorite: false,
  files: [{ name: "wedge.gcode", sha256: DIGEST }],
  fileIds: [7],
  gcodes: 1,
};

type Row = Omit<typeof print, "printer_id" | "error"> & {
  printer_id: number | null;
  error: string | null;
};

function product() {
  const prints: Row[] = [print];
  const api = { printers: [printer(1, "Voron"), printer(2, "Prusa")], prints };
  const machine = {
    received: [{ command: "upload", sha256: DIGEST, file: REMOTE }],
    files: { [REMOTE]: DIGEST },
    state: "printing",
    filename: REMOTE,
  };
  return { api, machine };
}

describe("what is read of a workshop", () => {
  let server: Server;
  let emulator = "";
  let world = product();
  beforeEach(async () => {
    world = product();
    server = createServer((request, response) => {
      const isBench = request.url?.startsWith("/bench-2");
      const seen = isBench ? { ...world.machine, state: "standby", received: [] } : world.machine;
      const isHistory = request.url?.includes("/server/history/list");
      const told = isHistory ? { result: { jobs: isBench ? [] : [run] } } : seen;
      const { printers, prints } = world.api;
      const asked = {
        "/api/printers": printers,
        "/api/fleet/queue": prints,
        "/api/models/1/print-jobs": [{ id: 5, filament_used_g: 2.98 }],
      };
      const [, answer] =
        Object.entries(asked).find(([path]) => request.url?.startsWith(path)) ?? [];
      response.setHeader("Content-Type", "application/json");
      response.end(JSON.stringify(answer ?? told));
    });
    await new Promise<void>((ready) => server.listen(0, "127.0.0.1", ready));
    const address = server.address();
    if (!(address instanceof Object)) throw new Error("The machines have no port");
    emulator = `http://127.0.0.1:${address.port}`;
  });
  afterEach(() => {
    server.closeAllConnections();
    server.close();
  });
  const json = async <T>(path: string): Promise<T> =>
    (await fetch(`${emulator}/api/${path}`)).json();
  const read = () => readWorkshop(json, emulator);

  it("joins what the product says to what the machine does", async () => {
    const { machines } = await read();
    expect(machines).toMatchObject([
      {
        name: "Voron",
        does: "printing",
        prints: DIGEST,
        drained: false,
        asks: false,
        received: [{ command: "upload", sha256: DIGEST }],
        runs: [{ id: "00000A", seconds: 540, whole: 600, mm: 1000 }],
      },
      { name: "Prusa", does: "ready", prints: null, drained: true, asks: true, runs: [] },
    ]);
  });
  it("names a print as its user does", async () => {
    const { prints } = await read();
    expect(prints).toMatchObject([
      {
        id: 5,
        fileId: 7,
        file: { name: "wedge.gcode", sha256: "0123456789ab" },
        printer: "Voron",
        state: "printing",
        gate: "none",
        outside: false,
        run: "00000A",
      },
    ]);
  });
  it.each([
    { state: "standby", does: "ready" },
    { state: "complete", does: "ready" },
    { state: "cancelled", does: "ready" },
    { state: "paused", does: "paused" },
    { state: "error", does: "error" },
  ])("takes a machine that says $state for $does", async ({ state, does }) => {
    world.machine.state = state;
    expect((await read()).machines[0]).toMatchObject({ does });
  });
  it.each([
    { state: "uploading", error: null, read: "printing" },
    { state: "started", error: null, read: "printing" },
    { state: "failed", error: "dispatch_outcome_unknown", read: "unknown" },
    { state: "failed", error: "refused", read: "failed" },
  ])("takes a print that is $state with $error for $read", async ({ state, error, ...as }) => {
    world.api.prints = [{ ...print, state, error }];
    expect((await read()).prints[0].state).toBe(as.read);
  });
  it.each([
    { source: "manual", outside: false },
    { source: "external", outside: true },
    { source: "printer_history", outside: true },
  ])("tells who began a print from $source", async ({ source, outside }) => {
    world.api.prints = [{ ...print, source }];
    expect((await read()).prints[0]).toMatchObject({ outside });
  });
  it.each<{ what: string; wrong: () => void }>([
    { what: "state of a machine", wrong: () => (world.machine.state = "exploding") },
    { what: "printer", wrong: () => (world.api.prints = [{ ...print, printer_id: 9 }]) },
    { what: "printer at all", wrong: () => (world.api.prints = [{ ...print, printer_id: null }]) },
    { what: "origin", wrong: () => (world.api.prints = [{ ...print, source: "guess" }]) },
  ])("fails for an unknown $what", async ({ wrong }) => {
    wrong();
    await expect(read()).rejects.toBeInstanceOf(ReadFailed);
  });
  it("is empty once every printer is gone", async () => {
    world.api.printers = [];
    expect(await read()).toEqual({ machines: [], prints: [] });
  });
  it("has whole digests of files that are known", async () => {
    const workshop = await read();
    expect(withDigests(workshop, []).prints[0].file.sha256).toBe(DIGEST);
    const [machine, ...others] = workshop.machines;
    const forgotten = { ...workshop, machines: [{ ...machine, received: [] }, ...others] };
    expect(withDigests(forgotten, []).prints[0].file.sha256).toBe("0123456789ab");
  });
  it("finds the digest of a print that no printer names by its file", async () => {
    world.api.prints = [{ ...print, remote_filename: "wedge.gcode" }];
    expect(withDigests(await read(), [model]).prints[0].file.sha256).toBe(DIGEST);
  });
  it("tells the filament of a print that the Library lists", async () => {
    const other = { ...model, id: 2, fileIds: [8] };
    const asked: string[] = [];
    const listed = async <T>(path: string): Promise<T> => {
      asked.push(path);
      return json(path);
    };
    const { prints } = await withFilament(await read(), [model, other], listed);
    expect(prints[0].grams).toBe(2.98);
    expect(asked).toEqual(["models/1/print-jobs"]);
  });
});

describe("the name of a file on a printer", () => {
  it.each([
    { remote: REMOTE, given: "wedge.gcode" },
    { remote: "existing.gcode", given: "existing.gcode" },
  ])("is told as its user knows it: $remote", ({ remote, given }) => {
    expect(givenName(remote)).toBe(given);
  });

  it.each([
    { given: "wedge.gcode", sent: "wedge.gcode" },
    { given: "slice 7 .gcode", sent: "slice-7.gcode" },
  ])("is compared as its printer knows it: $given", ({ given, sent }) => {
    expect(sentName(given)).toBe(sent);
  });
});
