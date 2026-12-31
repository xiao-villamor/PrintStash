/** The real launcher must never reset a foreign installation or seed a borrowed service. */
// @vitest-environment node
import { spawn } from "node:child_process";
import { once } from "node:events";
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  renameSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it, onTestFinished } from "vitest";

async function reserve() {
  const socket = createServer().listen(0, "127.0.0.1");
  await once(socket, "listening");
  const address = socket.address();
  // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Only TCP addresses have a port.
  if (!address || typeof address === "string") throw new Error("Missing test port");
  return { socket, port: String(address.port) };
}

async function sandbox(entry = "start-backend.sh") {
  const home = mkdtempSync(join(tmpdir(), "launcher-"));
  onTestFinished(() => rmSync(home, { recursive: true, force: true }));
  const backend = join(home, "backend");
  const script = `tests/e2e-real/scripts/${entry}`;
  const launcher = join(home, "frontend", script);
  mkdirSync(join(home, "frontend/tests/e2e-real/scripts"), { recursive: true });
  mkdirSync(join(home, "frontend/scripts"));
  copyFileSync(script, launcher);
  copyFileSync(
    "scripts/playwright-backend.py",
    join(home, "frontend/scripts/playwright-backend.py"),
  );
  mkdirSync(join(backend, ".venv/bin"), { recursive: true });
  writeFileSync(join(backend, ".venv/bin/python"), '#!/bin/sh\nexec python3 "$@"\n', {
    mode: 0o755,
  });
  const db = join(backend, "app/db");
  mkdirSync(db, { recursive: true });
  writeFileSync(
    join(db, "migrate.py"),
    `
import os, sys
from pathlib import Path
Path("../started").touch()
Path("../interval").write_text(os.environ.get("VAULT_ANALYTICS_TELEMETRY_INTERVAL", ""))
root = Path(os.environ["VAULT_DATA_ROOT"])
assert not os.environ.get("VAULT_DB_URL")
assert not os.environ.get("VAULT_STORAGE_BACKEND")
(root / "files" / "fixture").touch()
sys.exit(int(os.environ.get("FAIL", "0")))
`,
  );
  writeFileSync(
    join(backend, "uvicorn.py"),
    `
import os, signal, socket, sys
from pathlib import Path
class Config:
    def __init__(self, app, port, timeout_keep_alive):
        assert app == "app.main:app" and port == int(os.environ["PLAYWRIGHT_REAL_API_PORT"])
class Server:
    def __init__(self, config):
        self.started = True
    def run(self, sockets):
        root = Path(os.environ["VAULT_DATA_ROOT"])
        if (root / "foreign").exists():
            Path("../reopened").touch()
            sys.exit(19)
        assert (root / "files" / "fixture").exists()
        assert sockets[0].getsockname() == ("127.0.0.1", int(os.environ["PLAYWRIGHT_REAL_API_PORT"]))
        assert not sockets[0].getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        sockets[0].listen()
        if not (root / "restart").exists():
            (root / "restart").touch()
            if os.environ.get("REPLACE_ROOT"):
                root.rename(root.with_name("original"))
                root.mkdir()
                (root / "foreign").touch()
            sys.exit(143)
        print(root, flush=True)
        signal.pause()
`,
  );
  const data = join(home, "data");
  const { socket, port } = await reserve();
  await once(socket.close(), "close");
  const env: NodeJS.ProcessEnv = {
    PATH: process.env.PATH,
    TMPDIR: home,
    PLAYWRIGHT_REAL_API_PORT: port,
    PLAYWRIGHT_REAL_DATA_DIR: data,
    VAULT_BGCODE_EXECUTABLE: "/bin/false",
    VAULT_DB_URL: "foreign",
    VAULT_STORAGE_BACKEND: "s3",
    FAIL: "17",
  };
  async function run() {
    const child = spawn("bash", [launcher], { env, cwd: home, timeout: 5000 });
    const [status] = await once(child, "close");
    return status;
  }
  async function start() {
    delete env.FAIL;
    const child = spawn("bash", [launcher], { env, cwd: home });
    const closed = once(child, "close");
    onTestFinished(async () => {
      child.kill();
      await closed;
    });
    const output = await Promise.race([once(child.stdout, "data"), closed]);
    const root = String(output[0]).trim();
    expect(existsSync(join(root, "restart"))).toBe(true);
    return {
      root,
      async stop() {
        child.kill();
        return (await closed)[0];
      },
    };
  }
  return { home, data, env, run, start };
}

describe("start-backend.sh", () => {
  it("isolates concurrent runs across restarts", async () => {
    const first = await sandbox();
    delete first.env.PLAYWRIGHT_REAL_DATA_DIR;
    const a = await first.start();
    const second = await sandbox();
    delete second.env.PLAYWRIGHT_REAL_DATA_DIR;
    second.env.TMPDIR = first.home;

    const b = await second.start();

    expect(a.root).not.toBe(b.root);
    expect(await a.stop()).toBe(0);
    expect(existsSync(a.root)).toBe(false);
    expect(existsSync(b.root)).toBe(true);
    expect(await b.stop()).toBe(0);
    expect(existsSync(b.root)).toBe(false);
  });

  it.each([
    ["duckdb:///analytics.duckdb", "5s"],
    ["duckdb:///foreign.duckdb", ""],
    [undefined, ""],
  ])("restricts the test sampling interval for %s", async (url, expected) => {
    const { env, run, home } = await sandbox();
    env.VAULT_ANALYTICS_URL = url;
    env.VAULT_ANALYTICS_TELEMETRY_INTERVAL = "5s";
    expect(await run()).toBe(17);
    expect(readFileSync(join(home, "interval"), "utf8")).toBe(expected);
  });

  it("cleans a caller's fresh root after migration failure", async () => {
    const { data, run } = await sandbox();

    const result = await run();

    expect(result).toBe(17);
    expect(existsSync(data)).toBe(false);
  });

  it("refuses installation inside another run", async () => {
    const active = await (await sandbox()).start();
    const nested = await sandbox();
    nested.env.PLAYWRIGHT_REAL_DATA_DIR = join(active.root, "files", "other");

    expect(await nested.run()).toBe(1);
    expect(existsSync(join(nested.home, "started"))).toBe(false);
    expect(await active.stop()).toBe(0);
  });

  it("refuses to reopen a replacement after restart", async () => {
    const { env, run, home, data } = await sandbox();
    delete env.FAIL;
    env.REPLACE_ROOT = "1";

    expect(await run()).toBe(1);
    expect(existsSync(join(data, "foreign"))).toBe(true);
    expect(existsSync(join(home, "reopened"))).toBe(false);
  });

  it.each([
    ["start-backend.sh", "PLAYWRIGHT_REAL_DATA_DIR"],
    ["start-delivery-backend.sh", "PLAYWRIGHT_DELIVERY_DATA_DIR"],
    ["start-mcp-oauth-frontend.sh", "PLAYWRIGHT_MCP_STATE_DIR"],
  ])("preserves an existing directory for %s", async (entry, key) => {
    const { home, data, run, env } = await sandbox(entry);
    env[key] = data;
    mkdirSync(data);
    const sentinel = join(data, "sentinel");
    writeFileSync(sentinel, "foreign");

    const result = await run();

    expect(readFileSync(sentinel, "utf8")).toBe("foreign");
    expect(result).toBe(1);
    expect(existsSync(join(home, "started"))).toBe(false);
  });

  it("gives delivery a fresh private installation", async () => {
    const { home, data, run, env } = await sandbox("start-delivery-backend.sh");
    env.PLAYWRIGHT_DELIVERY_DATA_DIR = data;
    env.PLAYWRIGHT_DELIVERY_API_PORT = env.PLAYWRIGHT_REAL_API_PORT;
    const fake = join(home, "backend/tests/fakes");
    mkdirSync(fake, { recursive: true });
    writeFileSync(
      join(fake, "browser_delivery.py"),
      `
import os
from pathlib import Path
root = Path(os.environ["PLAYWRIGHT_DELIVERY_DATA_DIR"])
assert root == Path(os.environ["VAULT_DATA_ROOT"])
assert not os.environ.get("VAULT_DB_URL")
assert (root / "files").is_dir()
Path("../started").touch()
Path("../interval").write_text(os.environ.get("VAULT_ANALYTICS_TELEMETRY_INTERVAL", ""))
`,
    );

    expect(await run()).toBe(0);
    expect(existsSync(join(home, "started"))).toBe(true);
    expect(existsSync(data)).toBe(false);
  });

  it("starts only its own disposable MCP proxy", async () => {
    const { home, data, run, env } = await sandbox("start-mcp-oauth-frontend.sh");
    const bin = join(home, "frontend/node_modules/.bin");
    mkdirSync(bin, { recursive: true });
    const unified = join(home, "backend/unified");
    mkdirSync(unified);
    writeFileSync(join(unified, "nginx.conf"), "");
    writeFileSync(join(home, "frontend/nginx.conf"), "");
    writeFileSync(join(bin, "vite"), "#!/bin/sh\nexit 0\n", { mode: 0o755 });
    writeFileSync(
      join(bin, "openssl"),
      '#!/bin/sh\ntouch "$PLAYWRIGHT_MCP_STATE_DIR/tls/key.pem" "$PLAYWRIGHT_MCP_STATE_DIR/tls/cert.pem"\n',
      { mode: 0o755 },
    );
    writeFileSync(join(bin, "docker"), '#!/bin/sh\necho "$@" >> ../calls\n', { mode: 0o755 });
    env.PATH = `${bin}:${env.PATH}`;
    env.PLAYWRIGHT_MCP_STATE_DIR = data;

    expect(await run()).toBe(0);
    const calls = readFileSync(join(home, "calls"), "utf8").trim().split("\n");
    expect(calls).toHaveLength(1);
    expect(calls[0]).toMatch(/^run --rm /);
    expect(calls[0]).not.toContain("--name");
    expect(calls[0]).toContain(`source=${data}/nginx,`);
  });

  it("refuses a replacement at cleanup", async () => {
    const { data, start } = await sandbox();
    const active = await start();
    renameSync(data, data + "-original");
    mkdirSync(data);
    writeFileSync(join(data, "sentinel"), "foreign");

    expect(await active.stop()).toBe(1);
    expect(readFileSync(join(data, "sentinel"), "utf8")).toBe("foreign");
  });

  it.each(["relative", "traversal", "symlink", "ancestor", "empty"])(
    "rejects %s paths",
    async (kind) => {
      const { home, data, env, run } = await sandbox();
      symlinkSync(home, data);
      env.PLAYWRIGHT_REAL_DATA_DIR = {
        relative: "data",
        traversal: home + "/backend/../new",
        symlink: data,
        ancestor: data + "/new",
        empty: "",
      }[kind];

      const result = await run();

      expect(result).toBe(1);
      expect(existsSync(join(home, "started"))).toBe(false);
      expect(existsSync(join(home, "new"))).toBe(false);
    },
  );

  it.each(["0", "65536", "invalid", "duplicate"])("rejects %s port assignments", async (value) => {
    const { home, env, run } = await sandbox();
    env.PLAYWRIGHT_REAL_PORT = value === "duplicate" ? env.PLAYWRIGHT_REAL_API_PORT : value;

    expect(await run()).toBe(1);
    expect(existsSync(join(home, "started"))).toBe(false);
  });

  it("rejects backend environment files before migration", async () => {
    const { home, run } = await sandbox();
    writeFileSync(join(home, "backend/.env"), "VAULT_DB_URL=foreign");

    expect(await run()).toBe(1);
    expect(existsSync(join(home, "started"))).toBe(false);
  });

  it.each(["PLAYWRIGHT_REAL_API_PORT", "PLAYWRIGHT_REAL_PORT", "PLAYWRIGHT_MOCK_PRINTER_PORT"])(
    "refuses occupied %s before migration",
    async (key) => {
      const { home, data, env, run } = await sandbox();
      const { socket, port } = await reserve();
      onTestFinished(() => {
        socket.close();
      });
      env[key] = port;
      let connections = 0;
      socket.on("connection", (peer) => {
        connections++;
        peer.destroy();
      });

      const result = await run();

      expect(result).toBe(1);
      expect(existsSync(join(home, "started"))).toBe(false);
      expect(existsSync(data)).toBe(false);
      expect(socket.listening).toBe(true);
      expect(connections).toBe(0);
    },
  );
});
