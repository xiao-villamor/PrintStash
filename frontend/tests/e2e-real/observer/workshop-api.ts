import { addressOf, PRINTERS } from "../harness/bench.ts";
import { reach } from "./api.ts";
import type { Finished, StoredModel } from "./judge.ts";
import type { StoredMachine, StoredPrint, StoredWorkshop } from "./workshop-judge.ts";
import type { Gate, PrintState, Priority, Receipt } from "./workshop.ts";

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
type History = { result: { jobs: { job_id: string; print_duration?: number }[] } };

const REMOTE = /^(.*)__vault-f\d+-([\da-f]{12})(\.\w+)$/;
const BUSY = ["printing", "paused", "error"] as const;

/** The name that the user gave a file, from the one that the printer knows it by. */
export function givenName(remote: string): string {
  const [, stem, , extension] = REMOTE.exec(remote) ?? [];
  return stem === undefined ? remote : stem + extension;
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
 * machines themselves without the network that joins them to PrintStash.
 */
export async function readWorkshop(
  json: <T>(path: string) => Promise<T>,
  emulator: string,
): Promise<StoredWorkshop | undefined> {
  const printers = await json<ApiPrinter[]>("printers");
  if (!printers.length) return undefined;
  const nameOf = (id: number | null) => printers.find((one) => one.id === id)?.name ?? "nowhere";
  const machines = printers.map(async (printer): Promise<StoredMachine> => {
    const place = addressOf(emulator, PRINTERS[printer.id - 1]);
    const [seen, history] = await Promise.all([
      looked<Seen>(`${place}/emulator/seen`),
      looked<History>(`${place}/server/history/list?limit=100`),
    ]);
    const does = BUSY.find((state) => state === seen.state) ?? "ready";
    return {
      id: printer.id,
      name: printer.name,
      status: printer.status,
      drained: printer.drain_mode,
      asks: printer.operator_release_required,
      does,
      prints: does === "printing" || does === "paused" ? (seen.files[seen.filename] ?? null) : null,
      received: seen.received.map(({ command, sha256 }): Receipt => ({ command, sha256 })),
      runs: history.result.jobs.map((run) => ({
        id: run.job_id,
        seconds: run.print_duration ?? null,
      })),
    };
  });
  const prints = (await json<ApiPrint[]>(PRINTS)).map((print): StoredPrint => {
    const gate = print.operator_gate_state;
    const state = print.error === "dispatch_outcome_unknown" ? "unknown" : print.state;
    return {
      id: print.id,
      file: {
        name: givenName(print.remote_filename),
        sha256: REMOTE.exec(print.remote_filename)?.[2] ?? print.remote_filename,
      },
      fileId: print.file_id,
      printer: nameOf(print.printer_id),
      state: state === "uploading" || state === "started" ? "printing" : state,
      gate: gate === "not_required" ? "none" : gate,
      priority: print.priority,
      outside: print.source === "external",
      canRetry: print.retryable,
      seconds: print.actual_duration_s,
      run: print.provider_job_id,
    };
  });
  return { machines: await Promise.all(machines), prints };
}

/** The same prints, with the whole digest of each file that is still in the Library. */
export function withDigests(
  workshop: StoredWorkshop | undefined,
  models: StoredModel[],
): StoredWorkshop | undefined {
  if (!workshop) return undefined;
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
