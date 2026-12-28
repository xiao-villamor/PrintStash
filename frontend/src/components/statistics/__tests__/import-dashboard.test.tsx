/** Importing a dashboard file: nothing is stored until every printer and collection has an answer. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ScopeChoices } from "@/components/statistics/dashboard-panel";
import { ImportDashboard } from "@/components/statistics/import-dashboard";
import type { Dashboard, SubjectPreview } from "@/lib/api/dashboards";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const IMPORT = "/api/v1/analytics/dashboards/import";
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

async function openFile({
  printers = [],
  collections = [],
  content = JSON.stringify(FILE),
  routes,
}: {
  printers?: SubjectPreview[];
  collections?: SubjectPreview[];
  content?: string;
  routes?: RouteTable;
} = {}) {
  const user = userEvent.setup();
  const onImported = vi.fn<(dashboard: Dashboard) => void>();
  const app = renderApp(<ImportDashboard choices={CHOICES} onImported={onImported} />, {
    routes: {
      [`POST ${IMPORT}/preview`]: json({ name: "Fleet", panel_count: 1, printers, collections }),
      [`POST ${IMPORT}`]: json(MADE, 201),
      ...routes,
    },
  });
  await user.upload(
    screen.getByLabelText("Dashboard file"),
    new File([content], "fleet.json", { type: "application/json" }),
  );
  const dialog = within(await screen.findByRole("dialog", { name: "Import dashboard" }));
  const sent = () => {
    const call = app.requests().find(({ url }) => url === IMPORT);
    return call && JSON.parse(call.body);
  };
  return { ...app, user, dialog, onImported, sent };
}

describe("ImportDashboard", () => {
  it("sends the file with the matches it found", async () => {
    const { user, dialog, onImported, sent } = await openFile({
      printers: [subject(40, "Voron", { id: 5, name: "Voron" })],
      collections: [subject(80, "jigs", { id: 8, name: "jigs" })],
    });

    await user.click(dialog.getByRole("button", { name: "Import" }));

    await waitFor(() => expect(onImported).toHaveBeenCalledWith(MADE));
    expect(sent()).toEqual({
      file: FILE,
      name: "Fleet",
      printers: [{ source: 40, target: 5 }],
      collections: [{ source: 80, target: 8 }],
    });
  });

  it("waits for a printer it could not match", async () => {
    const { user, dialog, sent } = await openFile({ printers: [subject(40, "Prusa")] });
    expect(dialog.getByRole("button", { name: "Import" })).toBeDisabled();

    await user.click(dialog.getByRole("button", { name: /Printer “Prusa”/ }));
    await user.click(await screen.findByRole("option", { name: "Ender" }));
    await user.click(dialog.getByRole("button", { name: "Import" }));

    await waitFor(() => expect(sent()?.printers).toEqual([{ source: 40, target: 4 }]));
  });

  it("widens a panel to every collection", async () => {
    const { user, dialog, sent } = await openFile({ collections: [subject(80, null)] });

    await user.click(dialog.getByRole("button", { name: /Collection 80, not named in the file/ }));
    await user.click(await screen.findByRole("button", { name: "All collections" }));
    await user.click(dialog.getByRole("button", { name: "Import" }));

    await waitFor(() => expect(sent()?.collections).toEqual([{ source: 80, target: null }]));
  });

  it("offers a match beyond the collections it listed", async () => {
    const { dialog } = await openFile({
      collections: [subject(80, "deep/shelf", { id: 900, name: "deep/shelf" })],
    });

    expect(dialog.getByRole("button", { name: /Collection “deep\/shelf”/ })).toHaveTextContent(
      "deep/shelf",
    );
    expect(dialog.getByRole("button", { name: "Import" })).toBeEnabled();
  });

  it("asks for another name when the first is taken", async () => {
    const { user, dialog, onImported } = await openFile({
      routes: { [`POST ${IMPORT}`]: json({ detail: "dashboard_name_exists" }, 409) },
    });

    await user.click(dialog.getByRole("button", { name: "Import" }));

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "You already have a dashboard with this name.",
    );
    expect(onImported).not.toHaveBeenCalled();
  });

  it("says when a chosen printer is no longer available", async () => {
    const { user, dialog } = await openFile({
      printers: [subject(40, "Voron", { id: 5, name: "Voron" })],
      routes: { [`POST ${IMPORT}`]: json({ detail: "dashboard_subject_unavailable" }, 422) },
    });

    await user.click(dialog.getByRole("button", { name: "Import" }));

    expect(await dialog.findByRole("alert")).toHaveTextContent("no longer available to you");
  });

  it("refuses a file that is not JSON without sending it", async () => {
    const { dialog, requests } = await openFile({ content: "not json" });

    expect(dialog.getByRole("alert")).toHaveTextContent("not a dashboard this version");
    expect(requests().some(({ url }) => url.startsWith(IMPORT))).toBe(false);
  });

  it("refuses a file the server cannot read", async () => {
    const { dialog } = await openFile({
      routes: { [`POST ${IMPORT}/preview`]: json({ detail: [{ msg: "Input should be 1" }] }, 422) },
    });

    expect(dialog.getByRole("alert")).toHaveTextContent("not a dashboard this version");
    expect(dialog.getByRole("button", { name: "Choose another file" })).toBeEnabled();
  });
});
