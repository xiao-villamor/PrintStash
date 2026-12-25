/**
 * The bench stands between PrintStash and the printers. If it cut the wrong line, or lost what a
 * slow one still carries, the explorer would blame the product for it.
 */
// @vitest-environment node
import { createServer, type Server } from "node:http";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { emulatorOf, openBench, PRINTERS, type Bench } from "../e2e-real/harness/bench";

let emulator: Server;
let bench: Bench;
let asked: string[] = [];

beforeEach(async () => {
  asked = [];
  emulator = createServer((request, response) => {
    asked.push(`${request.method} ${request.url}`);
    response.setHeader("connection", "close");
    response.end(JSON.stringify({ files: { "anvil 1.gcode": "digest" } }));
  });
  await new Promise<void>((done) => {
    emulator.listen(0, "127.0.0.1", done);
  });
  const bound = emulator.address();
  if (!(bound instanceof Object)) throw new Error("The emulator has no port");
  bench = await openBench({ emulator: `http://127.0.0.1:${bound.port}` });
});
afterEach(async () => {
  await bench.close();
  await new Promise((done) => {
    emulator.close(done);
  });
});

const [voron, prusa] = PRINTERS;
const reach = (printer: string) =>
  fetch(`${bench.urlOf(printer)}/server/info`).then(
    (answer) => answer.text(),
    () => "out of reach",
  );

describe("the bench", () => {
  it("gives each printer an address of its own", async () => {
    await reach(voron);
    await reach(prusa);
    expect(asked).toEqual(["GET /server/info", "GET /bench-2/server/info"]);
  });
  it("joins a printer that was cut off again at the same address", async () => {
    const address = bench.urlOf(voron);
    await bench.connect(voron, "down");
    expect(await reach(voron)).toBe("out of reach");
    expect(await reach(prusa)).toContain("anvil");
    await bench.connect(voron, "up");
    expect(bench.urlOf(voron)).toBe(address);
    expect(await reach(voron)).toContain("anvil");
  });
  it("loses nothing on a slow line", async () => {
    await bench.connect(voron, "slow");
    expect(await reach(voron)).toContain("anvil");
  });
  it("loses only the answer to one start", async () => {
    const start = () =>
      fetch(`${bench.urlOf(prusa)}/printer/print/start?filename=a.gcode`, { method: "POST" }).then(
        (answer) => answer.text(),
        () => "no answer",
      );
    await bench.connect(prusa, "mute");
    expect(await reach(prusa)).toContain("anvil");
    expect(await start()).toBe("no answer");
    expect(await start()).toContain("anvil");
    expect(asked.filter((one) => one.startsWith("POST"))).toHaveLength(2);
  });
  it("reaches the screen of a printer that is cut off", async () => {
    await bench.connect(prusa, "down");
    await bench.act(prusa, "pause");
    expect(asked).toEqual(["POST /bench-2/emulator/pause"]);
  });
  it("starts the file with the bytes that were chosen", async () => {
    await bench.act(voron, "start", "digest");
    expect(asked.at(-1)).toBe("POST /emulator/start?filename=anvil%201.gcode");
    await expect(bench.act(voron, "start", "other")).rejects.toThrow("does not hold the file");
  });
  it("knows no other printer", () => {
    expect(() => bench.urlOf("Bambu")).toThrow("There is no printer Bambu");
  });
  it("gives each installation printers of its own", () => {
    expect(emulatorOf("one")).not.toEqual(emulatorOf("two"));
  });
});
