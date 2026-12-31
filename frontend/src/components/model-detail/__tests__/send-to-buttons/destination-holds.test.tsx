/** A printer record omits maintenance and finished parts, so the fleet summary decides who is proposed. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { SendToButtons } from "@/components/model-detail/send-to-buttons";
import { queryClient, queryKeys } from "@/lib/query-client";
import type { PrinterRead } from "@/types";
import { aPrinter, aPrintJob, aRevision } from "@/test-support/factories";
import { aFleetRow, aFleetSummary, type FleetRow } from "@/test-support/fleet-summary";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";

const file = aRevision({ id: 42, original_filename: "cube.gcode", is_recommended: true });
const first = aPrinter({ id: 1, name: "Atlas", is_default: true });
const second = aPrinter({ id: 2, name: "Borealis" });
const PRINTERS = "GET /api/v1/printers";
const SUMMARY = "GET /api/v1/fleet/summary";

const summary = (held: Partial<FleetRow>, printers: PrinterRead[] = [first, second]) =>
  json(
    aFleetSummary(
      printers.map((printer) => aFleetRow(printer, printer.id === first.id ? held : {})),
    ),
  );

function openDialog({
  preselectPrinterId,
  queue = false,
  ...options
}: RenderAppOptions & { preselectPrinterId?: number; queue?: boolean } = {}) {
  return renderApp(
    <SendToButtons
      open
      compact
      gcodeFiles={[file]}
      printerFiles={[]}
      preselectPrinterId={preselectPrinterId}
      initialDeliveryMode={queue ? "queue" : "send"}
    />,
    {
      ...options,
      routes: {
        [PRINTERS]: json([first, second]),
        "GET /api/v1/fleet/failed-destination": json(null),
        "POST /api/v1/fleet/compatibility": json({
          file_id: file.id,
          requirements: [],
          nozzle_diameter_mm: null,
          printers: [],
        }),
        ...options.routes,
      },
    },
  );
}

const destination = () => screen.findByRole("button", { name: "Destination" });
const submit = () => screen.getByRole("button", { name: "Send to printer" });
const proposesNone = () =>
  waitFor(() => expect(submit()).toHaveAccessibleDescription("Choose a printer to continue."));

beforeEach(() => window.localStorage.clear());
afterEach(() => queryClient.setQueryDefaults(queryKeys.fleetSummary, {}));

describe("the destination a send dialog proposes", () => {
  it.each([
    ["with a finished part on the bed", { pending_operator_release: true }],
    ["in maintenance", { maintenance: true }],
  ])("skips a default printer %s", async (_case, held) => {
    openDialog({ routes: { [SUMMARY]: summary(held) } });

    await waitFor(async () => expect(await destination()).toHaveTextContent("Borealis"));
    expect(await destination()).not.toHaveTextContent("Atlas");
  });

  it.each([
    ["Remove the finished part", { pending_operator_release: true }],
    ["Maintenance", { maintenance: true }],
  ])("names the hold of the printer it skipped: %s", async (reason, held) => {
    openDialog({ routes: { [SUMMARY]: summary(held) } });
    await waitFor(async () => expect(await destination()).toHaveTextContent("Borealis"));

    await userEvent.click(await destination());

    const option = await screen.findByRole("option", { name: /^Atlas/ });
    expect(option).toHaveTextContent(reason);
    expect(screen.getByRole("option", { name: /^Borealis/ })).not.toHaveTextContent(reason);
  });

  it("is none when the only printer waits for its part to be removed", async () => {
    openDialog({
      routes: {
        [PRINTERS]: json([first]),
        [SUMMARY]: summary({ pending_operator_release: true }, [first]),
      },
    });

    await proposesNone();
    expect(submit()).toBeDisabled();
  });

  it("still uploads to a held printer someone chooses", async () => {
    const app = openDialog({
      routes: {
        [SUMMARY]: summary({ pending_operator_release: true }),
        "POST /api/v1/printers/1/send": json(aPrintJob({ file_id: 42, printer_id: 1 })),
      },
    });
    await waitFor(async () => expect(await destination()).toHaveTextContent("Borealis"));
    await userEvent.click(await destination());
    await userEvent.click(await screen.findByRole("option", { name: /^Atlas/ }));
    await userEvent.click(screen.getByRole("option", { name: /^Borealis/ }));
    await userEvent.keyboard("{Escape}");

    await userEvent.click(submit());

    await waitFor(() => {
      const sent = app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/send"));
      expect(sent.map(({ url, body }) => [url, JSON.parse(body).start_print])).toEqual([
        ["/api/v1/printers/1/send", false],
      ]);
    });
  });

  it("keeps a held printer the caller asked for", async () => {
    openDialog({ preselectPrinterId: 1, routes: { [SUMMARY]: summary({ maintenance: true }) } });

    await waitFor(async () => expect(await destination()).toHaveTextContent("Atlas"));
    const chosen = within(screen.getByRole("dialog")).getByRole("listitem");
    await waitFor(() => expect(chosen).toHaveTextContent("Maintenance"));
  });

  it("opens on the printer the caller asked for without the summary", async () => {
    openDialog({ preselectPrinterId: 1, routes: { [SUMMARY]: () => new Promise(() => {}) } });

    await waitFor(async () => expect(await destination()).toHaveTextContent("Atlas"));
    await waitFor(() => expect(submit()).toBeEnabled());
  });

  it("waits for the summary before it proposes one", async () => {
    const answer = Promise.withResolvers<Response>();
    openDialog({ routes: { [SUMMARY]: () => answer.promise } });
    await proposesNone();

    answer.resolve(summary({ maintenance: true }));

    await waitFor(async () => expect(await destination()).toHaveTextContent("Borealis"));
  });

  it("does not replace a choice made before the summary arrives", async () => {
    const answer = Promise.withResolvers<Response>();
    const app = openDialog({ routes: { [SUMMARY]: () => answer.promise } });
    await userEvent.click(await destination());
    await userEvent.click(await screen.findByRole("option", { name: /^Atlas/ }));

    answer.resolve(summary({ maintenance: true }));

    await waitFor(() => expect(app.client.getQueryData(queryKeys.fleetSummary)).toBeDefined());
    await waitFor(() =>
      expect(screen.getByRole("option", { name: /^Atlas/ })).toHaveTextContent("Maintenance"),
    );
    expect(screen.getByRole("option", { name: /^Atlas/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("option", { name: /^Borealis/ })).toHaveAttribute(
      "aria-selected",
      "false",
    );
  });

  it("proposes none when the summary could not be read", async () => {
    const app = openDialog({ routes: { [SUMMARY]: json({ detail: "unavailable" }, 503) } });
    await waitFor(() =>
      expect(app.client.getQueryState(queryKeys.fleetSummary)?.status).toBe("error"),
    );
    await proposesNone();

    await userEvent.click(await destination());

    expect(await screen.findByRole("option", { name: /^Atlas/ })).toBeEnabled();
  });

  it("skips a printer the summary does not report", async () => {
    openDialog({ routes: { [SUMMARY]: json(aFleetSummary([aFleetRow(second)])) } });

    await waitFor(async () => expect(await destination()).toHaveTextContent("Borealis"));
    expect(await destination()).not.toHaveTextContent("Atlas");
  });

  it("does not move once the summary changes", async () => {
    const app = openDialog({ routes: { [SUMMARY]: summary({}) } });
    await waitFor(async () => expect(await destination()).toHaveTextContent("Atlas"));

    act(() =>
      app.client.setQueryData(
        queryKeys.fleetSummary,
        aFleetSummary([aFleetRow(first, { maintenance: true }), aFleetRow(second)]),
      ),
    );

    const chosen = within(screen.getByRole("dialog")).getByRole("listitem");
    await waitFor(() => expect(chosen).toHaveTextContent("Maintenance"));
    expect(await destination()).toHaveTextContent("Atlas");
  });

  it("rereads a summary left over from an earlier screen before it proposes one", async () => {
    queryClient.setQueryDefaults(queryKeys.fleetSummary, { staleTime: 0 });
    const answer = Promise.withResolvers<Response>();
    openDialog({
      seed: [[queryKeys.fleetSummary, aFleetSummary([aFleetRow(first), aFleetRow(second)])]],
      routes: { [SUMMARY]: () => answer.promise },
    });
    await proposesNone();

    answer.resolve(summary({ maintenance: true }));

    await waitFor(async () => expect(await destination()).toHaveTextContent("Borealis"));
  });

  it("skips a held printer for a member too", async () => {
    openDialog({
      auth: memberSession(),
      routes: { [SUMMARY]: summary({ pending_operator_release: true }) },
    });

    await waitFor(async () => expect(await destination()).toHaveTextContent("Borealis"));
  });

  it("starts a queue draft on a free printer", async () => {
    openDialog({ queue: true, routes: { [SUMMARY]: summary({ maintenance: true }) } });

    const printer = await screen.findByRole("button", { name: "Printer" });
    await waitFor(() => expect(printer).toHaveTextContent("Borealis"));
  });

  it("starts a queue draft on the default when the summary could not be read", async () => {
    openDialog({ queue: true, routes: { [SUMMARY]: json({ detail: "unavailable" }, 503) } });

    const printer = await screen.findByRole("button", { name: "Printer" });
    await waitFor(() => expect(printer).toHaveTextContent("Atlas"));
  });
});
