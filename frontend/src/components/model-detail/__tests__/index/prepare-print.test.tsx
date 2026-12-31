/** The Model page downloads its print dialog when someone asks for it, then keeps it. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { ModelDetail } from "@/components/model-detail";
import { sendDialog } from "@/components/model-detail/send-dialog-loader";
import { queryKeys } from "@/lib/query-client";
import { aCollection, aModel, aPrinter, aPrintJob, aRevision } from "@/test-support/factories";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { aFleetRow, aFleetSummary } from "@/test-support/fleet-summary";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import { similarityStatus } from "@/test-support/similarity";

const printer = aPrinter({ id: 7, name: "Workshop" });
const model = aModel({
  name: "Bracket",
  files: [
    aRevision({
      id: 32,
      version: 1,
      gcode_revision_number: 1,
      original_filename: "bracket.gcode",
      design_version_id: 10,
      is_recommended: true,
    }),
  ],
  active_design_version_id: 10,
  design_version_count: 1,
});

const revised = {
  ...model,
  files: [
    aRevision({
      id: 31,
      version: 1,
      gcode_revision_number: 1,
      original_filename: "slow.gcode",
      design_version_id: 10,
      is_recommended: false,
    }),
    aRevision({
      id: 32,
      version: 2,
      gcode_revision_number: 2,
      original_filename: "fast.gcode",
      design_version_id: 10,
      is_recommended: true,
    }),
  ],
};

function open(options: RenderAppOptions = {}, shown = model) {
  return renderApp(<ModelDetail model={shown} />, {
    at: "/models/1",
    ...options,
    seed: options.seed ?? [
      [queryKeys.tags, []],
      [queryKeys.printers, [printer]],
    ],
    routes: {
      "GET /api/v1/models/1/design-versions": json({
        model_id: 1,
        active_design_version_id: 10,
        total: 0,
        items: [],
        next_before: null,
      }),
      "GET /api/v1/models/1": json(shown),
      "GET /api/v1/models/1/print-jobs": json([]),
      "GET /api/v1/models/1/related-profiles": json({ items: [], has_more: false }),
      "GET /api/v1/models/1/artifact-outcomes": json([]),
      "GET /api/v1/models/1/printer-files": json([]),
      "GET /api/v1/models/1/provenance": json({ edit_version: 1, sources: [] }),
      "GET /api/v1/printers": json([printer]),
      "GET /api/v1/fleet/summary": json(aFleetSummary([aFleetRow(printer)])),
      "GET /api/v1/fleet/failed-destination": json(null),
      "POST /api/v1/fleet/compatibility": json({
        file_id: 32,
        requirements: [],
        nozzle_diameter_mm: null,
        printers: [],
      }),
      ...collectionTreeRoutes([aCollection()]),
      "GET /api/v1/tags": json([]),
      "GET /api/v1/similarity/status": json(similarityStatus()),
      "GET /api/v1/similarity/candidates": json({ items: [], next_cursor: null }),
      ...options.routes,
    },
  });
}

beforeAll(async () => {
  await import("@/components/model-detail/send-to-buttons");
});
beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  window.localStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const prepare = () => screen.findByRole("button", { name: "Prepare print" });
const dialog = () => screen.findByRole("dialog", { name: "Prepare print" });
const submit = () =>
  waitFor(() =>
    within(screen.getByRole("dialog", { name: "Prepare print" })).getByRole("button", {
      name: "Send to printer",
    }),
  );

describe("Preparing a print from the Model page", () => {
  it("reads nothing for the dialog until it is asked for", async () => {
    const app = open();
    await prepare();

    expect(app.requests().map(({ url }) => url)).not.toContain("/api/v1/fleet/summary");
    await userEvent.click(await prepare());

    await submit();
    expect(app.requests().map(({ url }) => url)).toContain("/api/v1/fleet/summary");
  });

  it("returns focus to its button when closed, then opens again", async () => {
    open();
    await userEvent.click(await prepare());
    await submit();

    await userEvent.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await prepare()).toHaveFocus();
    await userEvent.click(await prepare());
    expect(await submit()).toBeVisible();
  });

  it("stays open while its file is being sent", async () => {
    const answer = Promise.withResolvers<Response>();
    const app = open({ routes: { "POST /api/v1/printers/7/send": () => answer.promise } });
    await userEvent.click(await prepare());
    await waitFor(async () => expect(await submit()).toBeEnabled());
    await userEvent.click(await submit());
    const sends = () => app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/send"));
    await waitFor(() => expect(sends()).toHaveLength(1));

    await userEvent.keyboard("{Escape}");
    expect(await dialog()).toBeVisible();
    answer.resolve(json(aPrintJob({ file_id: 32, printer_id: 7 })));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await screen.findByRole("button", { name: "Record result ›" })).toBeVisible();
    expect(sends()).toHaveLength(1);
  });

  it("starts on the queue when there is no printer", async () => {
    open({
      seed: [
        [queryKeys.tags, []],
        [queryKeys.printers, []],
      ],
    });
    await userEvent.click(await prepare());

    expect(await screen.findByRole("radio", { name: "Add to queue" })).toBeChecked();
  });

  it("is not offered to someone who cannot see printers", async () => {
    open({ auth: memberSession() });
    await screen.findByRole("heading", { name: "Bracket" });

    expect(screen.queryByRole("button", { name: "Prepare print" })).not.toBeInTheDocument();
  });
});

describe("Preparing a print while its code downloads", () => {
  const frame = () => ({
    dialog: screen.getByRole("dialog", { name: "Prepare print" }),
    scrim: document.querySelector('[aria-hidden="true"][data-state]'),
  });

  async function waiting() {
    const download = Promise.withResolvers<Awaited<ReturnType<typeof sendDialog.load>>>();
    vi.spyOn(sendDialog, "loaded").mockReturnValue(null);
    vi.spyOn(sendDialog, "load").mockReturnValue(download.promise);
    const app = open({ at: "/models/1?tab=revisions&revision=31" }, revised);
    await screen.findByRole("button", { name: /Rev 1\b/, pressed: true });
    await userEvent.click(await prepare());
    await waitFor(() => expect(frame().dialog).toHaveAttribute("data-state", "open"));
    const arrive = async () => {
      download.resolve(await import("@/components/model-detail/send-to-buttons"));
      await submit();
    };
    return { app, arrive };
  }

  it("reserves the size the dialog will have", async () => {
    const { arrive } = await waiting();
    const reserved = frame().dialog.className;

    await arrive();

    expect(frame().dialog.className).toBe(reserved);
  });

  it("stays fully shown when the dialog takes over", async () => {
    const { arrive } = await waiting();
    const states: (string | undefined)[] = [];
    const observer = new MutationObserver((records) => {
      for (const { addedNodes } of records)
        for (const node of addedNodes)
          if (node instanceof HTMLElement)
            for (const layer of node.querySelectorAll<HTMLElement>(":scope > [data-state]"))
              states.push(layer.dataset.state);
    });
    observer.observe(document.body, { childList: true });

    await arrive();
    observer.disconnect();

    expect(states).toEqual(["open", "open"]);
    expect(frame().scrim).toHaveAttribute("data-state", "open");
  });

  it("holds focus until Escape gives it back to the button", async () => {
    const { arrive } = await waiting();
    await arrive();
    expect(document.activeElement?.closest("[role=dialog]")).toBe(frame().dialog);

    await userEvent.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await prepare()).toHaveFocus();
  });

  it("prints the inspected revision instead of the recommended one", async () => {
    const { app, arrive } = await waiting();
    await arrive();

    expect(frame().dialog).toHaveAccessibleDescription(/^Rev 1 · /);
    await waitFor(async () => expect(await submit()).toBeEnabled());
    await userEvent.click(await submit());
    const sent = () => app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/send"));
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(JSON.parse(String(sent()[0].body))).toMatchObject({ file_id: 31 });
  });
});
