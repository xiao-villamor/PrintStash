/**
 * An administrator behind Docker's bridge allows a range, finds an OctoPrint in it and adds it
 * with the one thing nobody can discover, its API key: typed, or allowed in OctoPrint.
 *
 * The range is this machine's own address alone, so the search never leaves it.
 */
import { spawn } from "node:child_process";
import { networkInterfaces } from "node:os";
import { BACKEND, PYTHON } from "../harness/prepared";
import { expect, test as base } from "../installations/fixtures";
import { collapseNavigationSidebar } from "../util";
import { OPERATOR } from "./workshop";

const API_KEY = "workshop-octoprint-key";

function ownPrivateAddress(): string {
  const own = Object.values(networkInterfaces())
    .flatMap((addresses) => addresses ?? [])
    .find(
      ({ address, family }) =>
        family === "IPv4" && /^(10|192\.168|172\.(1[6-9]|2\d|3[01]))\./.test(address),
    );
  if (!own) throw new Error("This journey needs a machine with a private IPv4 address.");
  return own.address;
}

const test = base.extend<{ octoprint: string }>({
  octoprint: async ({ site: _site }, use) => {
    const host = ownPrivateAddress();
    const child = spawn(
      PYTHON,
      ["-m", "printstash_core_testkit.mock_octoprint", `--host=${host}`, `--api-key=${API_KEY}`],
      { cwd: BACKEND, stdio: "ignore" },
    );
    const closed = new Promise<void>((resolve) => child.once("close", () => resolve()));
    const answers = () =>
      fetch(`http://${host}:5000/plugin/appkeys/probe`).then(
        ({ status }) => status,
        () => null,
      );
    try {
      await expect.poll(answers).toBe(204);
      await use(host);
    } finally {
      child.kill("SIGTERM");
      await closed;
    }
  },
});

test.describe("adding a printer without its address or key", () => {
  test("an administrator finds a printer on an allowed range", async ({ site, octoprint }) => {
    const workshop = await site.install("workshop", OPERATOR, {
      env: { VAULT_PRINTER_DISCOVERY_NETWORK: "bridge" },
    });
    const page = await site.signIn(workshop, OPERATOR);
    await collapseNavigationSidebar(page);
    await page.goto("/printers");
    await page.getByRole("button", { name: "Add printer", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Add printer" });
    const found = dialog.getByRole("region", { name: "Found on your network" });

    await test.step("an address outside the home network is refused", async () => {
      await found.getByLabel("Network range").fill("8.8.8.0/24");
      await found.getByRole("button", { name: "Search network" }).click();
      await expect(found.getByRole("alert")).toContainText("Only private home ranges");
    });

    await test.step("the allowed range is searched", async () => {
      await found.getByLabel("Network range").fill(`${octoprint}/32`);
      await found.getByRole("button", { name: "Search network" }).click();
      await found.getByRole("button", { name: "Add OctoPrint" }).click();
      await expect(dialog.getByText(`OctoPrint · ${octoprint}:5000`)).toBeVisible();
    });

    await test.step("a wrong key adds nothing", async () => {
      await dialog.getByLabel("Printer name").fill("Workshop Prusa");
      await dialog.getByLabel("API key").fill("wrong");
      await dialog.getByRole("button", { name: "Add printer", exact: true }).click();
      await expect(dialog.getByRole("alert")).toContainText("refused this password or key");
    });

    await test.step("the right key adds the printer", async () => {
      await dialog.getByLabel("API key").fill(API_KEY);
      await dialog.getByRole("button", { name: "Add printer", exact: true }).click();
      await expect(dialog).toBeHidden();
      await expect(page.getByRole("link", { name: "Workshop Prusa" })).toBeVisible();
    });

    await test.step("the printer is no longer offered", async () => {
      await page.reload();
      await page.getByRole("button", { name: "Add printer", exact: true }).click();
      await expect(found.getByText(`Asks every address in ${octoprint}/32.`)).toBeVisible();
      await expect(found.getByRole("button", { name: /^Add/ })).toHaveCount(0);
    });
  });

  test("an administrator allows PrintStash in OctoPrint", async ({ site, octoprint }) => {
    const workshop = await site.install("workshop", OPERATOR, {
      env: { VAULT_PRINTER_DISCOVERY_NETWORK: "off" },
    });
    const page = await site.signIn(workshop, OPERATOR);
    await collapseNavigationSidebar(page);
    const answers: string[] = [];
    page.on("response", async (response) => {
      if (/octoprint-key-requests|\/printers(\/|$)/.test(response.url()))
        answers.push(await response.text().catch(() => ""));
    });
    const address = `http://${octoprint}:5000`;
    const decide = async (decision: "allow" | "deny") => {
      const pending = () => fetch(`${address}/emulator/keys`).then((answer) => answer.json());
      await expect.poll(pending).toEqual(["PrintStash"]);
      await fetch(`${address}/emulator/keys/${decision}`, { method: "POST" });
    };
    await page.goto("/printers");
    await page.getByRole("button", { name: "Add printer", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Add printer" });
    await dialog.getByLabel("Printer name").fill("Workshop Prusa");
    await dialog.getByLabel("Integration").selectOption("octoprint");
    await dialog.getByLabel("OctoPrint URL").fill(address);
    await dialog.getByLabel("OctoPrint URL").blur();
    const ask = dialog.getByRole("button", { name: "Ask OctoPrint for a key" });

    await test.step("a refusal leaves the choice open", async () => {
      await ask.click();
      await decide("deny");
      await expect(dialog.getByRole("status")).toContainText("OctoPrint refused the request");
      await expect(dialog.getByLabel("API key")).toBeVisible();
    });

    await test.step("an allowed key adds the printer", async () => {
      await ask.click();
      await decide("allow");
      await expect(dialog.getByRole("status")).toContainText("No key to type");
      await dialog.getByRole("button", { name: "Add printer", exact: true }).click();
      await expect(dialog).toBeHidden();
      await expect(page.getByRole("link", { name: "Workshop Prusa" })).toBeVisible();
    });

    expect(answers).not.toEqual([]);
    expect(answers.join()).not.toMatch(/api_key"\s*:\s*"/);
  });
});
