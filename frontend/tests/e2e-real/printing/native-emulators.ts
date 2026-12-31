import { spawn } from "node:child_process";
import { BACKEND, PYTHON } from "../harness/prepared";
import type { Installation } from "../harness/installation";
import type { Page } from "../helpers";
import { expect, test as base } from "../installations/fixtures";
import { collapseNavigationSidebar } from "../util";
import { OPERATOR } from "./workshop";

export type Device = "flashforge" | "creality" | "duet" | "ultimaker" | "raise3d";
export type Endpoint = { origin: string; url: string; stop: () => Promise<void> };

type Scenario = Device | "protected_duet" | "idle_raise3d";
export type Monitor = {
  installation: Installation;
  page: Page;
  startDevice: (device: Scenario) => Promise<Endpoint>;
};

const FACTORIES = {
  protected_duet: "duet:protected_device",
  idle_raise3d: "raise3d:idle_device",
} as const;

function isFactory(device: Scenario): device is keyof typeof FACTORIES {
  return Object.hasOwn(FACTORIES, device);
}

export const test = base.extend<{ monitor: Monitor; recordTelemetry: boolean }>({
  recordTelemetry: [false, { option: true }],
  monitor: async ({ site, recordTelemetry }, use) => {
    const installation = await site.install("workshop", OPERATOR, {
      env: recordTelemetry
        ? {
            VAULT_ANALYTICS_URL: "duckdb:///analytics.duckdb",
            VAULT_ANALYTICS_TELEMETRY_ENABLED: "true",
            VAULT_ANALYTICS_TELEMETRY_INTERVAL: "5s",
          }
        : {},
    });
    const page = await site.signIn(installation, OPERATOR);
    await collapseNavigationSidebar(page);
    const stops = new Set<Endpoint["stop"]>();

    async function start(device: Scenario) {
      const factory = isFactory(device) ? FACTORIES[device] : `${device}:printing_device`;
      const child = spawn(
        PYTHON,
        [
          "-m",
          "uvicorn",
          `printstash_core_testkit.mock_${factory}`,
          "--factory",
          "--host=127.0.0.1",
          "--port=0",
          "--ws=wsproto",
          "--no-access-log",
          "--no-use-colors",
        ],
        { cwd: BACKEND, stdio: ["ignore", "ignore", "pipe"] },
      );
      const closed = new Promise<void>((resolve) => child.once("close", () => resolve()));
      async function stop() {
        child.kill("SIGTERM");
        const force = setTimeout(() => child.kill("SIGKILL"), 3000);
        try {
          await closed;
        } finally {
          clearTimeout(force);
          stops.delete(stop);
        }
      }
      stops.add(stop);

      let log = "";
      let failure: Error | undefined;
      child.once("error", (error) => {
        failure = error;
      });
      child.stderr.on("data", (chunk: Buffer) => {
        log = (log + chunk.toString()).slice(-8192);
      });
      const listening = /Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/;
      await expect
        .poll(() => failure?.message ?? log, { message: `Start ${device}` })
        .toMatch(listening);
      const origin = log.match(listening)?.[1];
      if (!origin) throw new Error(`Missing ${device} address: ${log}`);
      const url = device === "creality" ? origin.replace("http:", "ws:") : origin;
      return { origin, url, stop };
    }

    try {
      await use({ installation, page, startDevice: start });
    } finally {
      await Promise.all([...stops].map((stop) => stop()));
    }
  },
});
