import { createHash } from "node:crypto";
import { connect, createServer, type Server, type Socket } from "node:net";
import type { Installation } from "./installation.ts";

/** The printers of every start, by the name that they are registered with. */
export const PRINTERS = ["Voron", "Prusa"] as const;

const SLOW_MS = 400;
const PRINT_SECONDS = 3_600;

/**
 * The arguments of an emulator that serves the bench. A print would take an hour by itself, so
 * it only ends when somebody ends it.
 */
export const emulatorOf = (home: string): string[] => [
  "--controls",
  `--benches=${PRINTERS.length}`,
  `--print-seconds=${PRINT_SECONDS}`,
  "--no-native-spoolman",
  `--moonraker-instance-id=${createHash("md5").update(home).digest("hex")}`,
  "--announce-history-start",
];

/** Where the emulator serves a printer by itself, without the network between. */
export const addressOf = (emulator: string, printer: string): string => {
  const at = PRINTERS.findIndex((name) => name === printer);
  if (at < 0) throw new Error(`There is no printer ${printer}`);
  return at ? `${emulator}/bench-${at + 1}` : emulator;
};

/**
 * What somebody at the machine can do. `start` takes the digest of a file that it holds, and `clear` takes the
 * failed print from its screen.
 */
export type AtMachine = "finish" | "fail" | "pause" | "resume" | "cancel" | "start" | "clear";

/**
 * How the network between PrintStash and a printer is. One that is `mute` loses the answer to the
 * next start, and is up again then: the printer begins, and nobody hears of it on that call.
 */
export type Line = "up" | "slow" | "mute" | "down";

type Cable = { server: Server; port: number; sockets: Set<Socket>; line: Line };

const listen = (server: Server, port: number) =>
  new Promise<void>((done, fail) => {
    server.once("error", fail);
    server.listen(port, "127.0.0.1", () => done());
  });

async function layCable(target: URL): Promise<Cable> {
  const sockets = new Set<Socket>();
  const cable: Cable = { server: createServer(), port: 0, sockets, line: "up" };
  const carry = (from: Socket, to: Socket) => {
    from.on("data", (chunk) => {
      const pass = () => void (to.destroyed || to.write(chunk));
      if (cable.line === "slow") setTimeout(pass, SLOW_MS);
      else pass();
    });
    from.on("error", () => to.destroy());
    from.on("close", () => {
      sockets.delete(from);
      if (cable.line === "slow") setTimeout(() => void to.end(), SLOW_MS);
      else to.end();
    });
  };
  const isStart = (chunk: Buffer) => /^POST \S*\/printer\/print\/start\b/.test(chunk.toString());
  const loseAnswer = (chunk: Buffer, near: Socket, far: Socket) => {
    if (cable.line !== "mute" || !isStart(chunk)) return;
    cable.line = "up";
    far.removeAllListeners("data");
    far.once("data", () => near.destroy());
  };
  cable.server.on("connection", (near) => {
    const far = connect(Number(target.port), target.hostname);
    for (const socket of [near, far]) sockets.add(socket.setNoDelay(true));
    carry(near, far);
    carry(far, near);
    near.on("data", (chunk) => loseAnswer(chunk, near, far));
  });
  await listen(cable.server, 0);
  cable.server.unref();
  const bound = cable.server.address();
  if (!(bound instanceof Object)) throw new Error("The bench has no port");
  cable.port = bound.port;
  return cable;
}

const cut = ({ server, sockets }: Cable) =>
  new Promise<void>((done) => {
    server.close(() => done());
    for (const socket of sockets) socket.destroy();
  });

/**
 * The machines of the workshop, apart from PrintStash: what happens at their own screens, and
 * the network that joins them. Each printer has an address of its own, so that one can be out
 * of reach while the others work. A printer goes on printing while nobody can reach it.
 */
export async function openBench({ emulator }: Pick<Installation, "emulator">) {
  const cables = new Map<string, Cable>();
  for (const name of PRINTERS) cables.set(name, await layCable(new URL(emulator)));
  const cableOf = (printer: string): Cable => {
    const cable = cables.get(printer);
    if (!cable) throw new Error(`There is no printer ${printer}`);
    return cable;
  };
  const held = async (printer: string, sha256: string): Promise<string> => {
    const seen = await fetch(`${addressOf(emulator, printer)}/emulator/seen`);
    const { files }: { files: Record<string, string> } = await seen.json();
    const found = Object.keys(files).find((name) => files[name] === sha256);
    if (!found) throw new Error(`${printer} does not hold the file`);
    return found;
  };
  return {
    urlOf: (printer: string): string =>
      addressOf(`http://127.0.0.1:${cableOf(printer).port}`, printer),
    act: async (printer: string, does: AtMachine, sha256 = ""): Promise<void> => {
      const query =
        does === "start" ? `?filename=${encodeURIComponent(await held(printer, sha256))}` : "";
      const url = `${addressOf(emulator, printer)}/emulator/${does}${query}`;
      const answer = await fetch(url, { method: "POST" });
      if (!answer.ok) throw new Error(`${printer} cannot ${does}: ${answer.status}`);
    },
    connect: async (printer: string, line: Line): Promise<void> => {
      const cable = cableOf(printer);
      const before = cable.line;
      cable.line = line;
      if (line === "down" && before !== "down") return cut(cable);
      if (line !== "down" && before === "down") {
        await listen(cable.server, cable.port);
        cable.server.unref();
      }
    },
    close: async (): Promise<void> => {
      for (const cable of cables.values()) if (cable.line !== "down") await cut(cable);
    },
  };
}

export type Bench = Awaited<ReturnType<typeof openBench>>;
