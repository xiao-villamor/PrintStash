import { addressOf, PRINTERS } from "../harness/bench.ts";
import { reach, ReadFailed } from "./session.ts";
import type { Finished, StoredModel } from "./judge.ts";
import type { StoredMachine, StoredPrint, StoredWorkshop } from "./workshop-judge.ts";
import {
  isPrinting,
  type Gate,
  type Machine,
  type PrintState,
  type Priority,
  type Receipt,
} from "./workshop.ts";

type ApiPrinter = {
  id: number;
  name: string;
  status: string;
  drain_mode: boolean;
  operator_release_required: boolean;
};
type ApiPrint = {
  id: number;
  printer_id: number | null;
  file_id: number;
  remote_filename: string;
  state: PrintState | "uploading" | "started";
  source: string;
  retryable: boolean;
  priority: Priority;
  operator_gate_state: Exclude<Gate, "none"> | "not_required";
  actual_duration_s: number | null;
  provider_job_id: string | null;
  error: string | null;
  started_at: string | null;
};
type Seen = {
  received: { command: string; sha256: string }[];
  files: Record<string, string>;
  state: string;
  filename: string;
};
type History = {
  result: {
    jobs: {
      job_id: string;
      print_duration?: number;
      total_duration?: number;
      filament_used: number;
    }[];
  };
};

const REMOTE = /^(.*)__vault-f\d+-([\da-f]{12})(\.\w+)$/;
const DOES = new Map<string, Machine["does"]>([
  ["standby", "ready"],
  ["complete", "ready"],
  ["cancelled", "ready"],
  ["printing", "printing"],
  ["paused", "paused"],
  ["error", "error"],
]);
const IS_OUTSIDE = new Map([
  ["vault", false],
  ["manual", false],
  ["external", true],
  ["printer_history", true],
]);

function known<T>(values: Map<string, T>, value: string, what: string): T {
  const found = values.get(value);
  if (found === undefined) throw new ReadFailed(`${what} is "${value}", which nobody knows`);
  return found;
}

/** The name that the user gave a file, from the one that the printer knows it by. */
export function givenName(remote: string): string {
  const [, stem, , extension] = REMOTE.exec(remote) ?? [];
  return stem === undefined ? remote : stem + extension;
}

/** The name that a printer knows a file by, from the one that the queue shows. */
export function sentName(given: string): string {
  const dot = given.lastIndexOf(".");
  const stem = given.slice(0, dot).replace(/[^A-Za-z0-9._-]+/g, "-");
  return stem.replace(/^[.\-_]+|[.\-_]+$/g, "") + given.slice(dot);
}

const PRINTS = "fleet/queue?history_limit=100";

/** The prints that ended well, of an installation whose printers are not on the bench. */
export async function readFinished(json: <T>(path: string) => Promise<T>): Promise<Finished[]> {
  const prints = await json<ApiPrint[]>(PRINTS);
  return prints
    .filter(({ state, source, started_at: began }) => {
      return state === "completed" && source === "vault" && began !== null;
    })
    .map(({ id, file_id: fileId }) => ({ id, fileId }));
}

const looked = async <T>(url: string): Promise<T> => (await reach(url)).json();

/**
 * The printers of an installation and their prints, read from the public API, and at the
 * machines themselves without the network that joins them to PrintStash. An installation without
 * printers has an empty workshop. A state, an origin or a printer that is not known fails the read.
 */
export async function readWorkshop(
  json: <T>(path: string) => Promise<T>,
  emulator: string,
): Promise<StoredWorkshop> {
  const printers = await json<ApiPrinter[]>("printers");
  if (!printers.length) return { machines: [], prints: [] };
  const nameOf = (print: ApiPrint): string => {
    const found = printers.find(({ id }) => id === print.printer_id);
    if (!found) throw new ReadFailed(`print ${print.id} is on a printer that is not listed`);
    return found.name;
  };
  const reading = printers.map(async (printer): Promise<StoredMachine> => {
    const place = addressOf(emulator, PRINTERS[printer.id - 1]);
    const [seen, history] = await Promise.all([
      looked<Seen>(`${place}/emulator/seen`),
      looked<History>(`${place}/server/history/list?limit=100`),
    ]);
    const does = known(DOES, seen.state, `what ${printer.name} does`);
    return {
      id: printer.id,
      name: printer.name,
      status: printer.status,
      drained: printer.drain_mode,
      asks: printer.operator_release_required,
      does,
      prints: isPrinting(does) ? (seen.files[seen.filename] ?? null) : null,
      received: seen.received.map(({ command, sha256 }): Receipt => ({ command, sha256 })),
      runs: history.result.jobs.map((run) => ({
        id: run.job_id,
        seconds: run.print_duration ?? null,
        whole: run.total_duration ?? null,
        mm: run.filament_used,
      })),
    };
  });
  const [queue, ...machines] = await Promise.all([json<ApiPrint[]>(PRINTS), ...reading]);
  const prints = queue.map((print): StoredPrint => {
    const gate = print.operator_gate_state;
    const state = print.error === "dispatch_outcome_unknown" ? "unknown" : print.state;
    return {
      id: print.id,
      file: {
        name: givenName(print.remote_filename),
        sha256: REMOTE.exec(print.remote_filename)?.[2] ?? print.remote_filename,
      },
      fileId: print.file_id,
      printer: nameOf(print),
      state: state === "uploading" || state === "started" ? "printing" : state,
      gate: gate === "not_required" ? "none" : gate,
      priority: print.priority,
      outside: known(IS_OUTSIDE, print.source, `the origin of print ${print.id}`),
      canRetry: print.retryable,
      seconds: print.actual_duration_s,
      run: print.provider_job_id,
    };
  });
  return { machines, prints };
}

/** The same prints, with the filament that each took if it is of a Model in the Library. */
export async function withFilament(
  workshop: StoredWorkshop,
  models: StoredModel[],
  json: <T>(path: string) => Promise<T>,
): Promise<StoredWorkshop> {
  const printed = models.filter(({ fileIds }) =>
    workshop.prints.some(({ fileId, run }) => run !== null && fileIds.includes(fileId)),
  );
  const lists = await Promise.all(
    printed.map(({ id }) =>
      json<{ id: number; filament_used_g: number | null }[]>(`models/${id}/print-jobs`),
    ),
  );
  const grams = new Map(lists.flat().map((one) => [one.id, one.filament_used_g]));
  const prints = workshop.prints.map((print) => ({ ...print, grams: grams.get(print.id) }));
  return { ...workshop, prints };
}

/** The same prints, with the whole digest of each file that is still in the Library. */
export function withDigests(workshop: StoredWorkshop, models: StoredModel[]): StoredWorkshop {
  const known = [
    ...models.flatMap(({ files }) => files.map(({ sha256 }) => sha256)),
    ...workshop.machines.flatMap(({ received }) => received.map(({ sha256 }) => sha256)),
  ];
  const byId = new Map(
    models.flatMap(({ fileIds, files }) => fileIds.map((id, at) => [id, files[at].sha256])),
  );
  const prints = workshop.prints.map((print) => {
    const { sha256: said, name } = print.file;
    const whole =
      said === name ? byId.get(print.fileId) : known.find((one) => one.startsWith(said));
    const sha256 = whole ?? said;
    return { ...print, file: { ...print.file, sha256 } };
  });
  return { ...workshop, prints };
}
