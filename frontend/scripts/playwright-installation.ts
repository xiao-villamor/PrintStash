import { once } from "node:events";
import { createServer, type Server } from "node:net";
import { randomUUID } from "node:crypto";
import { tmpdir } from "node:os";
import { isAbsolute, join } from "node:path";

export function freshDataRoot() {
  return join(tmpdir(), `printstash-real-${randomUUID()}`);
}

export function seedEnvironment(env: NodeJS.ProcessEnv) {
  const root = env.PLAYWRIGHT_REAL_DATA_DIR;
  if (!root || !isAbsolute(root)) throw new Error("Missing absolute PLAYWRIGHT_REAL_DATA_DIR");
  return { PATH: env.PATH, VAULT_DATA_ROOT: root };
}

export function realInstallation(apiPort: number, port: number, extra: number[] = []) {
  const ports = [apiPort, port, ...extra];
  if (
    ports.some((value) => !Number.isInteger(value) || value < 1 || value > 65535) ||
    new Set(ports).size !== ports.length
  ) {
    throw new Error("Expected distinct real suite TCP ports");
  }
  const data = process.env.PLAYWRIGHT_REAL_DATA_DIR ?? freshDataRoot();
  process.env.PLAYWRIGHT_REAL_DATA_DIR = data;
  process.env.PLAYWRIGHT_REAL_API_PORT = String(apiPort);
  return {
    PLAYWRIGHT_REAL_DATA_DIR: data,
    PLAYWRIGHT_REAL_API_PORT: String(apiPort),
    PLAYWRIGHT_REAL_PORT: String(port),
    PLAYWRIGHT_REAL_EXTRA_PORTS: extra.join(","),
  };
}

export const backendShutdown = { signal: "SIGTERM", timeout: 15_000 } as const;

const roles = ["PLAYWRIGHT_REAL_PORT", "PLAYWRIGHT_REAL_API_PORT", "PLAYWRIGHT_MOCK_PRINTER_PORT"];

export async function selectPorts(env: NodeJS.ProcessEnv, reuseAssignment = false) {
  for (const key of roles) {
    const value = env[key];
    if (value !== undefined && !/^[1-9]\d{0,4}$/.test(value))
      throw new Error("Invalid real suite port");
  }
  if (reuseAssignment && roles.every((key) => env[key] !== undefined)) return {};
  const sockets: Server[] = [];
  const selected: Record<string, string> = {};
  try {
    const assigned = roles.filter((key) => env[key] !== undefined);
    const missing = roles.filter((key) => env[key] === undefined);
    for (const key of [...assigned, ...missing]) {
      const socket = createServer();
      sockets.push(socket);
      socket.listen(Number(env[key] ?? 0), "127.0.0.1");
      await once(socket, "listening");
      const address = socket.address();
      // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Node returns a string for named pipes. Only TCP addresses have a port.
      if (!address || typeof address === "string") throw new Error("Missing TCP port");
      selected[key] = String(address.port);
    }
    return selected;
  } finally {
    for (const socket of sockets) socket.close();
  }
}
