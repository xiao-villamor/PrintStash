/** Importing a dashboard file: nothing is stored until every printer and collection has an answer. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ScopeChoices } from "@/components/statistics/dashboard-panel";
import { ImportDashboard } from "@/components/statistics/import-dashboard";
import type { Dashboard, DashboardPanel, SubjectPreview } from "@/lib/api/dashboards";
import { overviewWindows } from "@/lib/statistics-overview";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const IMPORT = "/api/v1/analytics/dashboards/import";
const CAUSES = "/api/v1/analytics/metrics/failures_by_printer";
const FILE = { format: "printstash.statistics-dashboard", version: 1, name: "Fleet" };
const CHOICES: ScopeChoices = {
  printers: [
    { id: 4, name: "Ender" },
    { id: 5, name: "Voron" },
  ],
  collections: [{ id: 8, name: "Jigs" }],
  materials: [],
  admin: false,
  failures: {},
};
const MADE: Dashboard = {
  id: 7,
  name: "Fleet",
  panels: [],
  created_at: "2026-03-01T00:00:00Z",
  updated_at: "2026-03-01T00:00:00Z",
};

function subject(id: number, name: string | null, match: SubjectPreview["match"] = null) {
  return { id, name, match };
}

function causes(id: string, scope: { printer_id?: number; collection_id?: number }) {
  return {
    id,
    kind: "failure_causes",
    width: 1,
    printer_id: null,
    collection_id: null,
    material_type: null,
    sort_by: "value",
    direction: "desc",
    ...scope,
  } satisfies DashboardPanel;
}

function renderImport({
  printers = [],
  collections = [],
  panels = [],
  routes,
}: {
  printers?: SubjectPreview[];
  collections?: SubjectPreview[];
  panels?: DashboardPanel[];
  routes?: RouteTable;
} = {}) {
  const user = userEvent.setup();
  const onImported = vi.fn<(dashboard: Dashboard) => void>();
  const onClose = vi.fn<() => void>();
  const app = renderApp(
    <ImportDashboard
      choices={CHOICES}
      windows={overviewWindows({ kind: "preset", preset: "7d" }, new Date("2026-03-08T12:00:00Z"))}
      currency="EUR"
      onClose={onClose}
      onImported={onImported}
    />,
    {
      routes: {
        [`POST ${IMPORT}/preview`]: json({ name: "Fleet", panels, printers, collections }),
        [`POST ${IMPORT}`]: json(MADE, 201),
        [`GET ${CAUSES}`]: json({
          rows: [
            {
              keys: { failure_category: "clog", printer_id: 4 },
              n: 2,
              values: { failed: { value: 2, n: 2 } },
            },
          ],
          labels: { printers: { "4": "Ender" }, models: {}, collections: {} },
        }),
        ...routes,
      },
    },
  );
  const sent = () => {
    const call = app.requests().find(({ url }) => url === IMPORT);
    return call && JSON.parse(call.body);
  };
  return { ...app, user, onClose, onImported, sent };
}

function jsonFile(content: string) {
  return new File([content], "fleet.json", { type: "application/json" });
}

async function openFile(setup: Parameters<typeof renderImport>[0] = {}) {
  const app = renderImport(setup);
  await app.user.upload(screen.getByLabelText("Dashboard file"), jsonFile(JSON.stringify(FILE)));
  await screen.findByRole("button", { name: "Import" });
  return app;
}

describe("ImportDashboard", () => {
  it("sends the file with the matches it found", async () => {
    const { user, onImported, sent } = await openFile({
      printers: [subject(40, "Voron", { id: 5, name: "Voron" })],
      collections: [subject(80, "jigs", { id: 8, name: "jigs" })],
    });

    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() => expect(onImported).toHaveBeenCalledWith(MADE));
    expect(sent()).toEqual({
      file: FILE,
      name: "Fleet",
      printers: [{ source: 40, target: 5 }],
      collections: [{ source: 80, target: 8 }],
    });
  });

  it("waits for a printer it could not match", async () => {
    const { user, sent } = await openFile({ printers: [subject(40, "Prusa")] });
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: /Printer “Prusa”/ }));
    await user.click(await screen.findByRole("option", { name: "Ender" }));
    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() => expect(sent()?.printers).toEqual([{ source: 40, target: 4 }]));
  });

  it("widens a panel to every collection", async () => {
    const { user, sent } = await openFile({ collections: [subject(80, null)] });

    await user.click(screen.getByRole("button", { name: /Collection 80, not named in the file/ }));
    await user.click(await screen.findByRole("button", { name: "All collections" }));
    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() => expect(sent()?.collections).toEqual([{ source: 80, target: null }]));
  });

  it("offers a match beyond the collections it listed", async () => {
    const { user } = await openFile({
      collections: [subject(80, "deep/shelf", { id: 900, name: "deep/shelf" })],
    });

    await user.click(screen.getByRole("button", { name: "Change matches" }));

    expect(screen.getByRole("button", { name: /Collection “deep\/shelf”/ })).toHaveTextContent(
      "deep/shelf",
    );
    expect(screen.getByRole("button", { name: "Import" })).toBeEnabled();
  });

  it("gathers what it matched in one line", async () => {
    await openFile({
      printers: [
        subject(40, "Voron", { id: 5, name: "Voron" }),
        subject(41, "Ender", { id: 4, name: "Ender" }),
      ],
    });

    expect(screen.getByText("2 matched by name")).toBeVisible();
    expect(screen.getByText("Voron, Ender")).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Printer/ })).toBeNull();
  });

  it("sends another printer than the one it matched", async () => {
    const { user, sent } = await openFile({
      printers: [subject(40, "Voron", { id: 5, name: "Voron" })],
    });

    await user.click(screen.getByRole("button", { name: "Change matches" }));
    await user.click(screen.getByRole("button", { name: /Printer “Voron”/ }));
    await user.click(await screen.findByRole("option", { name: "Ender" }));
    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() => expect(sent()?.printers).toEqual([{ source: 40, target: 4 }]));
  });

  it("settles every printer still open at once", async () => {
    const { user, sent } = await openFile({
      printers: [subject(40, "Prusa"), subject(41, "Bambu"), subject(42, "Creality")],
    });
    await user.click(screen.getByRole("button", { name: /Printer “Prusa”/ }));
    await user.click(await screen.findByRole("option", { name: "Ender" }));
    expect(screen.getAllByText("2 left to choose")).not.toHaveLength(0);

    await user.click(
      screen.getByRole("button", { name: "Use all printers and collections for the rest" }),
    );
    await user.click(screen.getByRole("button", { name: "Import" }));

    await waitFor(() =>
      expect(sent()?.printers).toEqual([
        { source: 40, target: 4 },
        { source: 41, target: null },
        { source: 42, target: null },
      ]),
    );
  });

  it("says which panels read a printer it could not match", async () => {
    await openFile({
      printers: [subject(40, "Prusa"), subject(41, "Bambu")],
      panels: [
        causes("a", { printer_id: 40 }),
        causes("b", { printer_id: 41 }),
        causes("c", { printer_id: 41 }),
      ],
    });

    expect(screen.getByText("Used in Failure causes")).toBeVisible();
    expect(screen.getByText("Used in 2 panels")).toBeVisible();
  });

  it("previews a panel once its printer is chosen", async () => {
    const { user, requests } = await openFile({
      printers: [subject(40, "Prusa")],
      panels: [causes("a", { printer_id: 40 })],
    });
    const preview = within(screen.getByRole("list", { name: "Preview" }));
    expect(preview.getByText("Choose a printer")).toBeVisible();
    expect(requests().some(({ url }) => url.startsWith(CAUSES))).toBe(false);

    await user.click(screen.getByRole("button", { name: /Printer “Prusa”/ }));
    await user.click(await screen.findByRole("option", { name: "Ender" }));

    expect(await preview.findByRole("list", { name: "Failure causes" })).toHaveTextContent(
      "Nozzle clog",
    );
    const read = requests().find(({ url }) => url.startsWith(CAUSES));
    expect(new URL(read?.url ?? "", window.location.origin).searchParams.get("printer_id")).toBe(
      "4",
    );
  });

  it("asks for another name when the first is taken", async () => {
    const { user, onImported } = await openFile({
      routes: { [`POST ${IMPORT}`]: json({ detail: "dashboard_name_exists" }, 409) },
    });

    await user.click(screen.getByRole("button", { name: "Import" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "You already have a dashboard with this name.",
    );
    expect(onImported).not.toHaveBeenCalled();
  });

  it("says when a chosen printer is no longer available", async () => {
    const { user } = await openFile({
      printers: [subject(40, "Voron", { id: 5, name: "Voron" })],
      routes: { [`POST ${IMPORT}`]: json({ detail: "dashboard_subject_unavailable" }, 422) },
    });

    await user.click(screen.getByRole("button", { name: "Import" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("no longer available to you");
  });

  it("asks for everything again when another file replaces this one", async () => {
    const { user } = await openFile();

    await user.click(screen.getByRole("button", { name: "Replace" }));

    expect(screen.getByRole("textbox", { name: "Or paste the dashboard JSON" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
  });

  it("reads a dashboard pasted as text", async () => {
    const { user, sent } = renderImport();
    expect(screen.getByRole("button", { name: "Load" })).toBeDisabled();

    await user.click(screen.getByRole("textbox", { name: "Or paste the dashboard JSON" }));
    await user.paste(JSON.stringify(FILE));
    await user.click(screen.getByRole("button", { name: "Load" }));
    await user.click(await screen.findByRole("button", { name: "Import" }));

    await waitFor(() => expect(sent()?.file).toEqual(FILE));
  });

  it("reads a dashboard file dropped on it", async () => {
    renderImport();

    fireEvent.drop(screen.getByRole("button", { name: /Upload dashboard file/ }), {
      dataTransfer: { files: [jsonFile(JSON.stringify(FILE))] },
    });

    expect(await screen.findByRole("textbox", { name: "Name" })).toHaveValue("Fleet");
  });

  it.each(["Dashboards", "Cancel"])("stores nothing when %s leaves the view", async (name) => {
    const { user, onClose, sent } = await openFile();

    await user.click(screen.getByRole("button", { name }));

    expect(onClose).toHaveBeenCalledOnce();
    expect(sent()).toBeUndefined();
  });

  it("moves focus to the heading as each step opens", async () => {
    await openFile();

    expect(screen.getByRole("heading", { name: "Import dashboard" })).toHaveFocus();
  });

  it("refuses a file that is not JSON without sending it", async () => {
    const { user, requests } = renderImport();

    await user.upload(screen.getByLabelText("Dashboard file"), jsonFile("not json"));

    expect(await screen.findByRole("alert")).toHaveTextContent("not a dashboard this version");
    expect(requests().some(({ url }) => url.startsWith(IMPORT))).toBe(false);
  });

  it("refuses a file the server cannot read", async () => {
    const { user } = renderImport({
      routes: { [`POST ${IMPORT}/preview`]: json({ detail: [{ msg: "Input should be 1" }] }, 422) },
    });

    await user.upload(screen.getByLabelText("Dashboard file"), jsonFile(JSON.stringify(FILE)));

    expect(await screen.findByRole("alert")).toHaveTextContent("not a dashboard this version");
    expect(screen.getByRole("button", { name: /Upload dashboard file/ })).toBeEnabled();
  });
});
