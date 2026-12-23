import type { Page } from "@playwright/test";
import type { Artifact } from "../../observer/world.ts";
import type { Press } from "../act.ts";

const BUSY = 409;

type Data = Record<string, string | number | boolean>;
type Answer = { status: number; detail: string | null };
type Named = { id: number; name: string; status: string };
type Sent = { sha256: string | null; remote_filename: string };
type Held = { files: { id: number; original_filename: string }[] };

const addressAt = (page: Page, path: string) => new URL(`/api/v1/${path}`, page.url()).href;

async function read<T>(page: Page, path: string): Promise<T> {
  return (await page.request.get(addressAt(page, path))).json();
}

async function ask(page: Page, path: string, data: Data): Promise<Answer> {
  const answer = await page.request.post(addressAt(page, path), { data });
  const { detail = null } = await answer.json();
  return { status: answer.status(), detail };
}

async function printerAt(page: Page, printer: string): Promise<Named> {
  const found = (await read<Named[]>(page, "printers")).find(({ name }) => name === printer);
  if (!found) throw new Error(`There is no printer ${printer}`);
  return found;
}

/** Send the file of the Model that is open and start it, as its page would if it offered that. */
export async function sendAnyway(page: Page, file: Artifact, printer: string): Promise<Answer> {
  const [{ id }, { files }] = await Promise.all([
    printerAt(page, printer),
    read<Held>(page, new URL(page.url()).pathname.slice(1)),
  ]);
  const found = files.find(({ original_filename: name }) => name === file.name);
  if (!found) throw new Error(`The Model that is open has no ${file.name}`);
  return ask(page, `printers/${id}/send`, { file_id: found.id, start_print: true });
}

/** Start a file that the printer holds, as its page would if it offered that. */
export async function startAnyway(page: Page, file: Artifact, printer: string): Promise<Answer> {
  const { id } = await printerAt(page, printer);
  const files = await read<Sent[]>(page, `printers/${id}/files`);
  const found = files.find(({ sha256 }) => sha256 === file.sha256);
  if (!found) throw new Error(`${printer} has no ${file.name}`);
  return ask(page, `printers/${id}/start`, { remote_filename: found.remote_filename });
}

/** What decides whether a page offers a start, and how to find out about it. */
export type Choice<T> = {
  look: () => Promise<{ offers: boolean; seen: T }>;
  isOccupied: () => Promise<boolean>;
  reload: () => Promise<void>;
};

/** Whether PrintStash itself says that a printer has a print. */
export async function isOccupied(page: Page, printer: string): Promise<boolean> {
  return ["printing", "paused"].includes((await printerAt(page, printer)).status);
}

/**
 * Whether a page offers a start. A page that was open while a print ended may still withhold it,
 * and then its user loads it again.
 */
export async function chosen<T>({ look, isOccupied, reload }: Choice<T>) {
  const first = await look();
  if (first.offers || (await isOccupied())) return first;
  await reload();
  return look();
}

/**
 * A start that the page does not offer because the printer has a print. The page must say so, and
 * PrintStash must refuse it too if it is asked all the same. One that it accepts is not an
 * error here, because the observer sees what became of the print.
 */
export const withheld = (says: () => Promise<void>, ask: () => Promise<Answer>): Press => ({
  isWithheld: true,
  control: null,
  press: async () => {
    await says();
    const { status, detail } = await ask();
    if (status < 300 || (status === BUSY && detail === "printer_busy")) return;
    throw new Error(`The start was answered with ${status} ${detail}`);
  },
});
