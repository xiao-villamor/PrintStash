import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { promisify } from "node:util";
import { cameraAddressPending } from "./camera-network";
import { expect } from "./helpers";

const docker = promisify(execFile);

export type LanContainer = { url: string; stop: () => Promise<void> };

/**
 * Run a device in a container with an address of its own. PrintStash refuses a camera on
 * its own host, so an emulator started next to it would never show a picture.
 */
export async function startLanContainer(
  name: string,
  { options = [], command }: { options?: string[]; command: string[] },
  { port, health, status }: { port: number; health: string; status: number },
): Promise<LanContainer> {
  const network = process.env.PRINTSTASH_CAMERA_TEST_NETWORK ?? "bridge";
  const { stdout } = await docker("docker", [
    "run",
    "--rm",
    "-d",
    `--name=${name}`,
    `--network=${network}`,
    ...options,
    ...command,
  ]);
  const id = stdout.trim();
  const stop = async () => {
    await docker("docker", ["rm", "-f", id]);
  };
  try {
    const format = "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}";
    const { stdout: address } = await docker("docker", ["inspect", "-f", format, id]);
    const url = `http://${address.trim()}:${port}`;
    await expect
      .poll(async () => (await fetch(`${url}${health}`).catch(() => null))?.status)
      .toBe(status);
    const addresses = "/proc/net/if_inet6";
    if (existsSync(addresses)) {
      const link = ["exec", id, "cat", "/sys/class/net/eth0/iflink"];
      const peer = Number((await docker("docker", link)).stdout.trim());
      expect(peer, "Docker camera peer interface index").toBeGreaterThan(0);
      await expect
        .poll(async () => cameraAddressPending(peer, await readFile(addresses, "utf8")))
        .toBe(false);
    }
    return { url, stop };
  } catch (error) {
    await stop();
    throw error;
  }
}
