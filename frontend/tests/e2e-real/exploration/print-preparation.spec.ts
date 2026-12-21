/** Refreshes, withdrawals or a cancelled attempt must never change which print is delivered. */
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { setTimeout as latency } from "node:timers/promises";
import type { PrinterRead } from "@/types";
import {
  parseSeed,
  printJourney,
  SERVICE_PROBE,
  type Check,
  type Plate,
} from "../../../scripts/library-journey";
import { expect, test } from "../helpers";
import {
  addRevision,
  chooseRevision,
  expectSingleDelivery,
  observeSends,
  openInspector,
  openSendDialog,
  printerFiles,
  printerFirmware,
  refreshInspector,
  revisionPicker,
  withInspectorModel,
} from "../library-inspector";
import { gcodeFor } from "../util";

type Revision = {
  id: number;
  label: string | null;
  bytes: (plate: Plate | null) => Buffer;
};

const check = (title: Check, body: () => Promise<void>) => test.step(title, body);

function slicedProject(name: string) {
  const backend = resolve("../backend");
  const output = execFileSync(
    resolve(backend, ".venv/bin/python"),
    [
      "-c",
      `import base64, io, json, sys, zipfile
from tests.fixtures.three_mf_projects import build_sliced_project
archive = build_sliced_project(marker=sys.argv[1])
encode = lambda content: base64.b64encode(content).decode()
with zipfile.ZipFile(io.BytesIO(archive)) as source:
    plates = [encode(source.read(f"Metadata/plate_{n}.gcode")) for n in (1, 2)]
print(json.dumps([encode(archive), *plates]))`,
      name,
    ],
    { cwd: backend, encoding: "utf8" },
  );
  const parts: string[] = JSON.parse(output);
  const [archive, first, second] = parts.map((part) => Buffer.from(part, "base64"));
  return { archive, plates: { 1: first, 2: second } satisfies Record<Plate, Buffer> };
}

test.describe("Print preparation", () => {
  test("delivers only the confirmed choice to the emulator", async ({ page, request }) => {
    const seed = parseSeed(process.env.LIBRARY_SEED ?? "");
    const plan = printJourney(seed, process.env.LIBRARY_MINIMAL === "1");
    const name = `print-${seed}`;

    await withInspectorModel(page, request, name, async (model) => {
      const { modelId, printer } = model;
      const jobs = async () =>
        (await page.request.get(`/api/v1/models/${modelId}/print-jobs`)).json();
      const sliced = slicedProject(name);
      const candidate = await addRevision(
        page,
        modelId,
        { name: `${name}-B.gcode.3mf`, mimeType: "model/3mf", buffer: sliced.archive },
        { revision_label: "Candidate" },
      );
      const a: Revision = {
        id: model.fileId,
        label: null,
        bytes: () => Buffer.from(gcodeFor(name)),
      };
      const b: Revision = {
        id: candidate.id,
        label: "Candidate",
        bytes: (plate) => {
          if (plate === null) throw new Error("A sliced project needs a plate");
          return sliced.plates[plate];
        },
      };
      const live = [a, b];
      const destinations: PrinterRead[] = await (await page.request.get("/api/v1/printers")).json();
      expect(destinations.map(({ id }) => id)).toEqual([printer.id]);

      const sends = observeSends(page);
      const blocked: string[] = [];
      const problems: string[] = [];
      const withdrawn = new Set<number>();
      const target = `/api/v1/printers/${printer.id}/send`;
      const activated = Promise.withResolvers<void>();
      page.on("pageerror", () => problems.push("page"));
      page.on("response", (response) => {
        const file = /^\/api\/v1\/files\/(\d+)\//.exec(new URL(response.url()).pathname);
        if (response.status() >= 400 && !(file && withdrawn.has(Number(file[1]))))
          problems.push(`http-${response.status()}`);
      });
      page.on("requestfailed", (failed) => {
        if (!/ERR_(ABORTED|BLOCKED_BY_CLIENT)/.test(failed.failure()?.errorText ?? ""))
          problems.push("network");
      });
      await page.route(`**/api/v1/models/${modelId}`, async (route) => {
        await latency(plan.delay);
        await route.continue();
      });
      await page.route(/\/api\/v1\/(printers|fleet|spoolman)\//, async (route) => {
        const outgoing = route.request();
        const { pathname } = new URL(outgoing.url());
        const reads = ["GET", "HEAD", "OPTIONS"].includes(outgoing.method());
        if (reads || pathname === "/api/v1/fleet/compatibility") return route.continue();
        if (pathname === target && outgoing.postDataJSON().start_print === false) {
          await activated.promise;
          await latency(plan.delay);
          return route.continue();
        }
        blocked.push(`${outgoing.method()} ${pathname}`);
        return route.abort("blockedbyclient");
      });

      await openInspector(page, model);
      let recommended = a;
      let chosen: { revision: Revision; plate: Plate | null } | null = null;
      let dialog = page.getByRole("dialog");
      let relabels = 0;

      const optionName = (revision: Revision) =>
        `Rev ${live.indexOf(revision) + 1}` +
        (revision.label ? ` · ${revision.label}` : "") +
        (revision === recommended ? " · Recommended" : "");
      const submit = () => dialog.getByRole("button", { name: "Send to printer", exact: true });
      const plateOptions = () => dialog.getByRole("group", { name: "Sliced plate" });
      const expectNoOrders = async () => {
        expect(await jobs()).toEqual([]);
        expect(await printerFiles(request, name)).toEqual([]);
        expect(sends).toEqual([]);
        expect(blocked).toEqual([]);
        expect(await printerFirmware(request)).toEqual({ filename: "", state: "standby" });
      };
      const expectChoice = async () => {
        if (chosen === null) {
          await expect(revisionPicker(dialog)).toContainText("Choose a revision");
          await expect(submit()).toBeDisabled();
          return;
        }
        const { revision, plate } = chosen;
        await expect(revisionPicker(dialog)).toContainText(optionName(revision));
        if (plate === null) await expect(plateOptions()).toHaveCount(0);
        else
          await expect(
            plateOptions().getByRole("radio", { name: `Plate 0${plate}` }),
          ).toBeChecked();
        await expect(dialog.getByRole("button", { name: "Destination" })).toContainText(
          printer.name,
        );
        await expect(
          dialog.getByRole("checkbox", { name: "Start print immediately" }),
        ).not.toBeChecked();
        await expect(submit()).toBeEnabled();
      };
      const refresh = async () => {
        const revision = chosen?.revision ?? recommended;
        revision.label = `Reviewed ${++relabels}`;
        await refreshInspector(page, modelId, { fileId: revision.id, label: revision.label }, () =>
          page.evaluate(() => {
            window.dispatchEvent(new Event("offline"));
            window.dispatchEvent(new Event("online"));
          }),
        );
        await expect(page.locator("#model-drawer")).toContainText(revision.label);
        expect(problems).toEqual([]);
        await check(chosen ? "Check chosen revision" : "Check withdrawn revision", expectChoice);
      };
      const replaceRecommended = async () => {
        const buffer = Buffer.from(gcodeFor(`${name}-C`));
        const { id } = await addRevision(
          page,
          modelId,
          { name: `${name}-C.gcode`, mimeType: "text/plain", buffer },
          { revision_label: "Replacement", is_recommended: "true" },
        );
        recommended = { id, label: "Replacement", bytes: () => buffer };
        live.push(recommended);
      };
      const withdraw = async (revision: Revision) => {
        withdrawn.add(revision.id);
        live.splice(live.indexOf(revision), 1);
        const removed = await page.request.delete(
          `/api/v1/models/${modelId}/files/${revision.id}/revision`,
        );
        expect(removed.ok()).toBe(true);
        if (chosen?.revision === revision) chosen = null;
        await refresh();
      };
      const choose = async (plate: Plate) => {
        await chooseRevision(page, dialog, new RegExp(`^${optionName(b)}`));
        await plateOptions().getByText(`Plate 0${plate}`).click();
        chosen = { revision: b, plate };
        await check("Check chosen revision", expectChoice);
      };
      const cancel = async (close: () => Promise<void>) => {
        await close();
        await check("Check cancelled print", async () => {
          await expect(dialog).toHaveCount(0);
          await expectNoOrders();
        });
        chosen = null;
      };
      const send = async (activate: () => Promise<void>) => {
        await expectNoOrders();
        if (chosen === null) throw new Error("A journey must confirm a print before sending");
        const { revision, plate } = chosen;
        await check("Check single delivery", async () => {
          const sent = page.waitForResponse(
            (response) =>
              response.request().method() === "POST" && new URL(response.url()).pathname === target,
          );
          await activate();
          activated.resolve();
          await expectSingleDelivery(page, request, await sent, {
            ...model,
            fileId: revision.id,
            dialog,
            sends,
            plate,
            bytes: revision.bytes(plate),
          });
          expect(blocked).toEqual([]);
          expect(await printerFirmware(request)).toEqual({ filename: "", state: "standby" });
        });
      };

      const perform = {
        open: async () => {
          dialog = await openSendDialog(page);
          chosen = { revision: recommended, plate: null };
          await check("Check opened revision", expectChoice);
        },
        "choose-b-plate-1": () => choose(1),
        "choose-b-plate-2": () => choose(2),
        refresh,
        "withdraw-b": () => withdraw(b),
        "replace-a": async () => {
          await replaceRecommended();
          await withdraw(a);
        },
        "replace-b": async () => {
          await replaceRecommended();
          await withdraw(b);
        },
        "cancel-button": () =>
          cancel(() => dialog.getByRole("button", { name: "Cancel", exact: true }).click()),
        "cancel-escape": () => cancel(() => page.keyboard.press("Escape")),
        "send-double-click": () => send(() => submit().dblclick()),
        "send-double-enter": () =>
          send(async () => {
            await submit().focus();
            await page.keyboard.press("Enter");
            await page.keyboard.press("Enter");
          }),
        "send-same-tick": () =>
          send(() =>
            submit().evaluate((button: HTMLButtonElement) => {
              button.click();
              button.click();
            }),
          ),
      } satisfies Record<(typeof plan.actions)[number], () => Promise<void>>;

      try {
        for (const action of plan.actions) await test.step(action, perform[action]);
      } catch (error) {
        await test.step(SERVICE_PROBE, async () => {
          expect((await page.request.get("/api/v1/health")).ok()).toBe(true);
          await printerFirmware(request);
        });
        throw error;
      }
      expect(problems).toEqual([]);
    });
    expect(await (await page.request.get("/api/v1/printers")).json()).toEqual([]);
  });
});
