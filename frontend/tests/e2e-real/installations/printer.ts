import { readFileSync } from "node:fs";
import { join } from "node:path";
import { freePort, startService, type Service } from "./installation";

/** `commands` lists the requests that change the printer, in arrival order, without reads. */
export type Emulator = Service & {
  url: string;
  commands: () => string[];
};

/** Reserve an address first, so a printer can be registered while it is switched off. */
export async function reserveEmulator(home: string) {
  const port = await freePort();
  const url = `http://127.0.0.1:${port}`;
  return {
    url,
    async switchOn(): Promise<Emulator> {
      const log = join(home, "emulator.log");
      const service = await startService(
        ["bash", "tests/e2e-real/scripts/start-mock-printer.sh", "--log-requests"],
        {
          env: { HOME: home, PLAYWRIGHT_MOCK_PRINTER_PORT: String(port) },
          log,
          url: `${url}/printer/info`,
        },
      );
      const commands = () =>
        [...readFileSync(log, "utf8").matchAll(/"((?!GET|HEAD|OPTIONS)[A-Z]+ \S+) HTTP/g)].map(
          ([, request]) => request,
        );
      return { ...service, url, commands };
    },
  };
}
