import { printerCommands } from "../harness/installation.ts";
import { sha256 } from "./api.ts";
import { reach } from "./session.ts";
import type { Printed } from "./judge.ts";

/**
 * What the printer emulator of an installation received since `mark`.
 *
 * The emulator writes each request in its log. It starts with a file it never received,
 * whose bytes it cannot return, so files present at the first read are left out.
 */
export async function connectPrinter({ home, emulator }: { home: string; emulator: string }) {
  let seen = printerCommands(home).length;
  const list = async (): Promise<{ path: string; modified: number }[]> =>
    (await (await reach(`${emulator}/server/files/list`)).json()).result;
  const writes = async () => (await list()).map(({ path, modified }) => `${path}@${modified}`);
  const own = new Set(await writes());
  let known = own;
  const read = async (): Promise<Printed> => {
    const received = (await list()).filter(({ path, modified }) => !own.has(`${path}@${modified}`));
    const files = received.map(async ({ path, modified }) => {
      const url = `${emulator}/server/files/gcodes/${encodeURIComponent(path)}`;
      const bytes = new Uint8Array(await (await reach(url)).arrayBuffer());
      return { path, sha256: sha256(bytes), fresh: !known.has(`${path}@${modified}`) };
    });
    return { commands: printerCommands(home).slice(seen), files: await Promise.all(files) };
  };
  const forget = async ({ commands }: Printed) => {
    seen += commands.length;
    known = new Set(await writes());
  };
  return { read, forget };
}
