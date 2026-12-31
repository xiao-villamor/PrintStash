/** A printer's history opens on a printer, puts its weakest revisions first and names its failure causes. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { PrinterPrintHistory } from "@/components/printer-print-history";
import { aPrinter } from "@/test-support/factories";
import { reading } from "@/test-support/readings";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";

const HISTORY = "/api/v1/models/stats/prints/printers/4";
const CAUSES = "GET /api/v1/analytics/metrics/failures_by_category";

function revision(fileId: number, name: string) {
  return { file_id: fileId, model_name: name, filename: `${name}.gcode`, version: 1, label: null };
}

function totals(completed: number, failed: number) {
  return { completed, failed, cancelled: 0, known_cost: completed, total_cost: completed };
}

function cause(category: string, failed: number) {
  return {
    keys: { failure_category: category },
    n: failed,
    values: { failed: { value: failed, n: failed } },
  };
}

function renderHistory(routes: RouteTable = {}) {
  return renderApp(
    <PrinterPrintHistory range={{ kind: "preset", preset: "30d" }} currency="EUR" />,
    {
      routes: {
        "GET /api/v1/printers": json([
          aPrinter({ id: 4, name: "Ender" }),
          aPrinter({ id: 5, name: "Voron" }),
        ]),
        [`GET ${HISTORY}`]: json({
          totals: totals(10, 4),
          end_at: "2026-01-31T00:00:00Z",
          revisions: [
            { ...totals(8, 0), revision: revision(1, "Cube") },
            { ...totals(1, 3), revision: revision(2, "Clip") },
            { ...totals(1, 1), revision: revision(3, "Hinge") },
          ],
          has_more: false,
        }),
        [`GET ${HISTORY}/jobs`]: json({
          items: [
            {
              id: 9,
              filename: "Clip.gcode",
              state: "failed",
              revision: revision(2, "Clip"),
              failure_category: null,
              error: "provider_error",
              occurred_at: "2026-01-30T10:00:00Z",
              cost: null,
              finish_photo_id: null,
              review: null,
              can_review: false,
            },
          ],
          has_more: false,
        }),
        [CAUSES]: (request: string) =>
          json({
            rows: new URL(request, window.location.origin).searchParams.has("printer_id")
              ? [cause("clog", 3), cause("adhesion", 1)]
              : [cause("clog", 3), cause("adhesion", 5)],
          }),
        ...routes,
      },
    },
  );
}

describe("PrinterPrintHistory", () => {
  it("opens on the first printer without asking", async () => {
    renderHistory();

    expect(await screen.findByRole("button", { name: "Printer" })).toHaveTextContent("Ender");
    const summary = within(await screen.findByRole("region", { name: "Period summary" }));
    expect(summary.getByText(reading("71.4%"))).toBeVisible();
    expect(await screen.findByRole("table", { name: "Print jobs" })).toBeVisible();
  });

  it("says why a print failed beside its state", async () => {
    renderHistory();

    const jobs = within(await screen.findByRole("table", { name: "Print jobs" }));
    expect(jobs.getByText("The printer integration reported an error.")).toBeVisible();
  });

  it("lists the revision failing most often first", async () => {
    renderHistory();

    const table = await screen.findByRole("table", { name: "G-code revisions" });
    expect(
      within(table)
        .getAllByRole("rowheader")
        .map((row) => row.textContent),
    ).toEqual(["Clip · v1Clip.gcode", "Hinge · v1Hinge.gcode", "Cube · v1Cube.gcode"]);
  });

  it("sets this printer's failure causes against the fleet", async () => {
    renderHistory();

    const causes = within(await screen.findByRole("region", { name: "Failure causes" }));
    const items = await causes.findAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "Nozzle clog3of 3 in the fleet",
      "Adhesion1of 5 in the fleet",
    ]);
  });

  it("draws each cause as its share of the fleet's", async () => {
    renderHistory();

    const causes = within(await screen.findByRole("region", { name: "Failure causes" }));
    const items = await causes.findAllByRole("listitem");
    await waitFor(() =>
      expect(items.map((item) => item.querySelector<HTMLElement>("[style]")?.style.width)).toEqual([
        "100%",
        "20%",
      ]),
    );
  });

  it("counts a corrected cause once the statistics catch up", async () => {
    const socket: EventSocket = {
      onopen: null,
      onclose: null,
      onmessage: null,
      send() {},
      close() {},
    };
    setEventSocketFactory(async () => socket);
    let category = "unknown";
    renderHistory({ [CAUSES]: () => json({ rows: [cause(category, 1)] }) });
    const causes = within(await screen.findByRole("region", { name: "Failure causes" }));
    expect(await causes.findByRole("listitem")).toHaveTextContent("Unknown");

    category = "firmware_error";
    act(() => socket.onmessage?.({ data: '{"type":"analytics_changed"}' }));

    await waitFor(
      () => expect(causes.getByRole("listitem")).toHaveTextContent("Firmware error1of 1"),
      { timeout: 4000 },
    );
  }, 10_000);

  describe("asking how a print came out", () => {
    const QUESTION = "Did it come out well?";
    const print = (id: number, more = {}) => ({
      id,
      filename: `Part ${id}.gcode`,
      state: "completed",
      revision: revision(2, "Clip"),
      failure_category: null,
      occurred_at: "2026-01-30T10:00:00Z",
      cost: 2.5,
      finish_photo_id: null,
      review: null,
      can_review: true,
      ...more,
    });
    const rows = async (items: object[]) => {
      const app = renderHistory({ [`GET ${HISTORY}/jobs`]: json({ items, has_more: false }) });
      const table = await screen.findByRole("table", { name: "Print jobs" });
      return { ...app, rows: within(table).getAllByRole("row").slice(1) };
    };

    it("asks in the row of the latest print only", async () => {
      const { rows: listed } = await rows([print(9), print(8), print(7)]);

      expect(
        listed.map((row) => within(row).queryByRole("group", { name: QUESTION }) !== null),
      ).toEqual([true, false, false]);
    });

    it("keeps every answer already given in its row", async () => {
      const review = { verdict: "good", failure_category: null, reviewed_at: "2026-01-30T11:00Z" };
      const { rows: listed } = await rows([print(9), print(8, { review })]);

      expect(within(listed[1]!).getByRole("button", { name: /^Edit answer/ })).toBeVisible();
    });

    it("asks about an older print once it is opened", async () => {
      const user = userEvent.setup();
      const app = await rows([print(9), print(8)]);
      app.route({ "PUT /api/v1/print-jobs/8/review": json({}) });

      await user.click(screen.getByRole("button", { name: "Part 8.gcode" }));
      const dialog = within(screen.getByRole("dialog", { name: "Part 8.gcode" }));
      expect(dialog.getByText(/^Clip · v1 · .*€2\.50$/)).toBeVisible();
      await user.click(dialog.getByRole("button", { name: "Yes" }));

      await waitFor(() =>
        expect(app.requestsWithMethod("PUT").map(({ url }) => url)).toEqual([
          "/api/v1/print-jobs/8/review",
        ]),
      );
    });
  });

  it("says when failure causes need print analytics", async () => {
    renderHistory({ [CAUSES]: json({ status: "unavailable", reason: "disabled" }) });

    expect(await screen.findByText("Failure causes need print analytics.")).toBeVisible();
  });

  it("edits the cause of a bad print through its answer", async () => {
    renderHistory({
      [`GET ${HISTORY}/jobs`]: json({
        items: [
          {
            id: 9,
            filename: "Clip.gcode",
            state: "completed",
            revision: revision(2, "Clip"),
            failure_category: "clog",
            occurred_at: "2026-01-30T10:00:00Z",
            cost: null,
            finish_photo_id: 12,
            review: {
              verdict: "bad",
              failure_category: "clog",
              reviewed_at: "2026-01-30T11:00:00Z",
            },
            can_review: true,
          },
        ],
        has_more: false,
      }),
    });

    const table = within(await screen.findByRole("table", { name: "Print jobs" }));
    expect(
      table.getByRole("button", { name: "Edit answer: Came out badly · Nozzle clog" }),
    ).toBeVisible();
    expect(table.queryByRole("button", { name: /^Edit failure category/ })).toBeNull();
    expect(table.getByRole("button", { name: "Open the photo of Clip.gcode" })).toBeVisible();
  });

  it("narrows the jobs to one revision until the filter is cleared", async () => {
    const user = userEvent.setup();
    const { requests } = renderHistory();
    const jobRequests = () =>
      requests()
        .filter(({ url }) => url.startsWith(`${HISTORY}/jobs`))
        .map(({ url }) => new URL(url, window.location.origin).searchParams.get("revision"));
    const revisions = await screen.findByRole("table", { name: "G-code revisions" });

    await user.click(
      within(within(revisions).getByRole("row", { name: /Clip/ })).getByRole("button", {
        name: "View jobs",
      }),
    );
    await waitFor(() => expect(jobRequests().at(-1)).toBe("2"));
    const viewClip = within(within(revisions).getByRole("row", { name: /Clip/ })).getByRole(
      "button",
      { name: "View jobs" },
    );
    expect(viewClip).toHaveAttribute("aria-pressed", "true");
    await user.click(screen.getByRole("button", { name: "Clear revision filter" }));

    expect(viewClip).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("button", { name: "Clear revision filter" })).toBeNull();
  });

  it("sorts the revisions by the column chosen", async () => {
    const user = userEvent.setup();
    renderHistory();
    const table = await screen.findByRole("table", { name: "G-code revisions" });

    await user.click(within(table).getByRole("button", { name: "Revision" }));

    expect(
      within(table)
        .getAllByRole("rowheader")
        .map((row) => row.textContent),
    ).toEqual(["Clip · v1Clip.gcode", "Cube · v1Cube.gcode", "Hinge · v1Hinge.gcode"]);
  });

  it("attaches the selected card video to the completed Bambu attempt", async () => {
    const path = "/api/v1/printers/4/jobs/17/timelapse";
    const file = { name: "run2.mp4", size_bytes: 1234, delete_etag: '"tag"' };
    const { requests } = renderHistory({
      "GET /api/v1/printers": json([aPrinter({ id: 4, provider: "bambu_lan", name: "X1C" })]),
      [`GET ${HISTORY}/jobs`]: json({
        items: [
          {
            id: 17,
            filename: "Clip.gcode",
            state: "completed",
            revision: revision(2, "Clip"),
            occurred_at: "2026-01-30T10:00:00Z",
            cost: null,
          },
        ],
        has_more: false,
      }),
      [`GET ${path}`]: json(null),
      "GET /api/v1/printers/4/card/timelapse": json([file]),
      [`POST ${path}`]: json({ token: "saved", name: file.name, state: "ready" }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Timelapse" }));
    await userEvent.click(await screen.findByRole("button", { name: "Attach" }));
    expect(await screen.findByRole("button", { name: "Remove copy" })).toBeVisible();
    expect(requests().some((r) => r.method === "POST" && r.body === JSON.stringify(file))).toBe(
      true,
    );
  });
});
