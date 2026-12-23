import { setTimeout as pause } from "node:timers/promises";
import { PRINTERS, type Bench } from "../../harness/bench.ts";
import { started, worked, type Machine, type Workshop } from "../../observer/workshop.ts";
import type { Intent } from "../../observer/world.ts";
import type { Call, StartState } from "../act.ts";
import { artifact } from "../files.ts";

const DEADLINE_MS = 60_000;
const POLL_MS = 100;

const PRINTER_TO_RELEASE = "Prusa";

const ready = (name: string): Machine => ({
  name,
  does: "ready",
  asks: name === PRINTER_TO_RELEASE,
  drained: false,
  line: "up",
  behind: null,
  received: [],
});

const begun = (workshop: Workshop): Workshop =>
  workshop.prints
    .filter(({ state }) => state === "queued")
    .reduce((after, print) => started(after, print), workshop);

const asked = (workshop: Workshop, model: string, printer: string): Workshop =>
  worked(
    workshop,
    {
      do: "queue-print",
      model,
      file: artifact(`${model}.gcode`),
      printer,
      copies: 1,
      priority: "normal",
    },
    0,
  )[0];

/** The printers and prints that `stock` asks for, so that a start which went wrong is found. */
export function given(start: StartState): Intent[] {
  if (!hasPrinters(start)) return [];
  const idle: Workshop = { machines: PRINTERS.map(ready), prints: [] };
  if (start !== "busy") return [{ do: "set-up", workshop: idle }];
  const first = begun(asked(asked(idle, "wedge", "Voron"), "anvil", PRINTER_TO_RELEASE));
  const waiting = asked(asked(first, "clamp", "Voron"), "wedge", PRINTER_TO_RELEASE);
  const finish = { do: "happen", printer: PRINTER_TO_RELEASE, what: "finish", file: null } as const;
  return [{ do: "set-up", workshop: worked(waiting, finish, 0)[0] }];
}

type Listed = { id: number; name?: string; status?: string; state?: string };

/** Whether a start has printers. */
export const hasPrinters = (start: StartState) => start === "workshop" || start === "busy";

/**
 * Register the printers, and for a `busy` start give them prints: one that runs with another
 * behind it, and one that ended and waits for its operator, with another behind it too.
 */
export async function stock(call: Call, start: StartState, bench: Bench | null): Promise<void> {
  if (!hasPrinters(start)) return;
  if (!bench) throw new Error(`The start ${start} needs a bench`);
  const list = async (path: string): Promise<Listed[]> => (await call("GET", path)).json();
  const until = async (path: string, isDone: (found: Listed[]) => boolean) => {
    const deadline = performance.now() + DEADLINE_MS;
    while (!isDone(await list(path))) {
      if (performance.now() > deadline) throw new Error(`The start ${start} is not ready: ${path}`);
      await pause(POLL_MS);
    }
  };
  const ids = new Map<string, number>();
  for (const name of PRINTERS) {
    const printer = {
      name,
      provider: "moonraker",
      moonraker_url: bench.urlOf(name),
      operator_release_required: name === PRINTER_TO_RELEASE,
    };
    const answer = await call("POST", "printers", JSON.stringify(printer));
    ids.set(name, (await answer.json()).id);
  }
  await until("printers", (found) => found.every(({ status }) => status === "ready"));
  if (start !== "busy") return;

  const models = await list("models?limit=50");
  const queue = async (printer: string, model: string): Promise<number> => {
    const id = models.find(({ name }) => name === model)?.id;
    const { files } = await (await call("GET", `models/${id}`)).json();
    const asked = { printer_id: ids.get(printer), file_id: files[0].id, strategy: "manual" };
    return (await (await call("POST", "fleet/queue", JSON.stringify(asked))).json()).id;
  };
  const isIn = (id: number, state: string) => (found: Listed[]) =>
    found.some((print) => print.id === id && print.state === state);
  const first = await queue("Voron", "wedge");
  const done = await queue(PRINTER_TO_RELEASE, "anvil");
  await until("fleet/queue", isIn(first, "printing"));
  await until("fleet/queue", isIn(done, "printing"));
  await queue("Voron", "clamp");
  await queue(PRINTER_TO_RELEASE, "wedge");
  await bench.act(PRINTER_TO_RELEASE, "finish");
  await until("fleet/queue", isIn(done, "completed"));
}
