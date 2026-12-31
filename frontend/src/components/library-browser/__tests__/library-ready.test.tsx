/**
 * The Library narrowed to what can be printed now: two sections, one reason when
 * there is nothing, and a Print action that keeps the printer, plate and Revision
 * the list chose. The ordinary Library must not ask for any of it.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it } from "vitest";
import { ModelBrowser } from "@/components/model-grid";
import { LibraryStartupProvider } from "@/lib/library-startup-provider";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import {
  aModel,
  aModelFacets,
  aModelListItem,
  aPrintableModel,
  aPrintablePage,
  aPrinter,
  aRevision,
} from "@/test-support/factories";
import { outlinerRoutes } from "@/test-support/outliner";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { NothingPrintable, PrintableGroup, PrintablePage } from "@/types/printable";

const PRINTABLE = "/api/v1/models/browse/printable";

function query(url: string) {
  return new URL(url, "http://printstash.test").searchParams;
}

function answers(pages: Partial<Record<PrintableGroup, PrintablePage>>): RouteTable {
  return {
    [`GET ${PRINTABLE}`]: (url) =>
      json(query(url).get("group") === "check" ? (pages.check ?? aPrintablePage()) : pages.ready),
  };
}

function renderLibrary(at: string, routes: RouteTable = {}) {
  const app = renderApp(
    <LibraryStartupProvider active={false}>
      <ModelBrowser />
    </LibraryStartupProvider>,
    {
      at,
      routes: {
        "GET /api/v1/models/facets": json(aModelFacets()),
        "GET /api/v1/models/browse/revision": json({
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: "g1",
        }),
        "GET /api/v1/models/browse": json({
          items: [{ kind: "model", model: aModelListItem({ id: 90, name: "Unsliced" }) }],
          total: 1,
          next_cursor: null,
          browse_revision: "r1",
          authorization_revision: "a1",
          geometry_revision: null,
        }),
        "GET /api/v1/saved-views": json([]),
        "GET /api/v1/documents": json([]),
        "GET /api/v1/tags": json([]),
        "GET /api/v1/printers": json([aPrinter({ id: 1, name: "Voron" })]),
        ...collectionTreeRoutes([]),
        ...outlinerRoutes([], [], []),
        ...routes,
      },
    },
  );
  return {
    ...app,
    printable: () =>
      app
        .requests()
        .filter((request) => request.url.includes(PRINTABLE))
        .map((request) => query(request.url)),
  };
}

const clip = aPrintableModel({
  model: aModelListItem({ id: 1, name: "Cable clip", effective_role: "edit" }),
});
const vague = aPrintableModel({
  model: aModelListItem({ id: 2, name: "Lamp", effective_role: "edit" }),
  choice: "untested",
  filament_g: null,
  sliced_for: "Bambu Lab X1 Carbon",
  reasons: ["sliced_for_other", "weight_unknown"],
});

describe("LibraryReadyResults", () => {
  beforeAll(async function loadDeferredCode() {
    await import("@/components/library-browser/library-ready");
    await import("@/components/model-detail/send-to-buttons");
  });

  it("leaves the ordinary Library without a printable read", async () => {
    const app = renderLibrary("/");
    await screen.findByText("Unsliced");
    expect(app.printable()).toEqual([]);
  });

  it("asks with the filters the Library already has", async () => {
    const app = renderLibrary(
      "/?q=clip&tag=desk&sort=name-asc&ready=1&ready_within=10800",
      answers({ ready: aPrintablePage([clip]) }),
    );
    await screen.findByText("Cable clip");
    const groups = app.printable().map((params) => params.get("group"));
    expect(groups.sort()).toEqual(["check", "ready"]);
    expect(Object.fromEntries(app.printable()[0]!)).toMatchObject({
      q: "clip",
      tag: "desk",
      sort: "name-asc",
      ready_printer_id: "1",
      ready_within_s: "10800",
    });
  });

  it("puts the facts of what can start now on one line", async () => {
    renderLibrary("/?ready=any", answers({ ready: aPrintablePage([clip]) }));
    const section = await screen.findByRole("region", { name: "Ready to print" });
    expect(within(section).getByTitle("Voron · 1h 30m · 34g")).toBeVisible();
    expect(within(section).getByText("Rev 2 · Recommended")).toBeVisible();
    expect(screen.queryByText("Unsliced")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Check first" })).not.toBeInTheDocument();
  });

  it("keeps a Model with a missing fact apart with its reasons", async () => {
    renderLibrary(
      "/?ready=any",
      answers({ ready: aPrintablePage([clip]), check: aPrintablePage([vague]) }),
    );
    const section = await screen.findByRole("region", { name: "Check first" });
    expect(within(section).getByText("Lamp")).toBeVisible();
    expect(
      within(section).getByText("Sliced for Bambu Lab X1 Carbon · Filament needed unknown"),
    ).toBeVisible();
    expect(within(section).getByTitle("Voron · 1h 30m")).toBeVisible();
  });

  it.each<[NothingPrintable, string]>([
    ["no_printer", "You have no printer to print on"],
    ["no_free_printer", "No printer is free"],
    ["no_loaded_filament", "No loaded filament matches"],
    ["no_match", "No model fits right now"],
  ])("explains an empty list: %s", async (nothing, text) => {
    renderLibrary("/?ready=any", answers({ ready: aPrintablePage([], { nothing }) }));
    expect(await screen.findByText(text)).toBeVisible();
  });

  it("returns to every Model from an empty list", async () => {
    renderLibrary("/?ready=any&ready_within=3600", answers({ ready: aPrintablePage() }));
    await userEvent.click(await screen.findByRole("button", { name: "Show all models" }));
    expect(await screen.findByText("Unsliced")).toBeVisible();
    expect(window.location.search).not.toContain("ready");
  });

  it("says why nothing is ready above what needs a check", async () => {
    renderLibrary(
      "/?ready=any",
      answers({
        ready: aPrintablePage([], { nothing: "no_loaded_filament" }),
        check: aPrintablePage([vague]),
      }),
    );
    const section = await screen.findByRole("region", { name: "Ready to print" });
    expect(within(section).getByText("No loaded filament matches")).toBeVisible();
    expect(screen.getByRole("region", { name: "Check first" })).toBeVisible();
  });

  it("keeps asking while an answer is empty but the list goes on", async () => {
    const app = renderLibrary("/?ready=any", {
      [`GET ${PRINTABLE}`]: (url) => {
        const params = query(url);
        if (params.get("group") === "check") return json(aPrintablePage());
        return json(
          params.has("cursor")
            ? aPrintablePage([clip])
            : aPrintablePage([], { next_cursor: "later", nothing: null }),
        );
      },
    });
    expect(await screen.findByText("Cable clip")).toBeVisible();
    expect(app.printable().filter((params) => params.get("cursor") === "later")).toHaveLength(1);
  });

  it("adds the next page when more is asked for", async () => {
    const first = Array.from({ length: 30 }, (_, index) =>
      aPrintableModel({ model: aModelListItem({ id: index + 10, name: `Part ${index}` }) }),
    );
    renderLibrary("/?ready=any", {
      [`GET ${PRINTABLE}`]: (url) => {
        const params = query(url);
        if (params.get("group") === "check") return json(aPrintablePage());
        return json(
          params.has("cursor")
            ? aPrintablePage([clip])
            : aPrintablePage(first, { next_cursor: "later" }),
        );
      },
    });
    await screen.findByText("Part 0");
    expect(screen.queryByText("Cable clip")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("Cable clip")).toBeVisible();
  });

  it("states that the filament left was not compared", async () => {
    renderLibrary(
      "/?ready=any",
      answers({ ready: aPrintablePage([clip], { filament_amounts: "unavailable" }) }),
    );
    expect(await screen.findByText(/Spoolman did not answer/)).toBeVisible();
  });

  it("recovers from a refused read", async () => {
    const app = renderLibrary("/?ready=1", {
      [`GET ${PRINTABLE}`]: json({ detail: "printer_permission_denied" }, 403),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Your role does not allow this printer action.",
    );
    app.route(answers({ ready: aPrintablePage([clip]) }));
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Cable clip")).toBeVisible();
  });

  it("opens the composer on the Revision it listed", async () => {
    renderLibrary("/?ready=any", {
      ...answers({ ready: aPrintablePage([{ ...clip, printer_id: 2, printer_name: "Ender" }]) }),
      "GET /api/v1/printers": json([
        aPrinter({ id: 1, name: "Voron" }),
        aPrinter({ id: 2, name: "Ender" }),
      ]),
      "GET /api/v1/models/1": json(
        aModel({
          files: [
            aRevision({ id: 7, version: 1, gcode_revision_number: 2 }),
            aRevision({ id: 8, version: 2, gcode_revision_number: 3, is_recommended: true }),
          ],
        }),
      ),
      "GET /api/v1/models/1/printer-files": json([]),
      "GET /api/v1/fleet/failed-destination": json(null),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Print Cable clip on Ender" }));
    const composer = await screen.findByRole("dialog", { name: /Rev 2/ });
    await waitFor(() =>
      expect(within(composer).getByRole("button", { name: "Destination" })).toHaveTextContent(
        "Ender",
      ),
    );
  });

  it("opens the composer on the plate it listed", async () => {
    renderLibrary("/?ready=any", {
      ...answers({ ready: aPrintablePage([{ ...clip, plate_index: 2 }]) }),
      "GET /api/v1/models/1": json(
        aModel({ files: [aRevision({ id: 7, original_filename: "clip.gcode.3mf" })] }),
      ),
      "GET /api/v1/models/1/printer-files": json([]),
      "GET /api/v1/fleet/failed-destination": json(null),
      "GET /api/v1/files/7/gcode-plates": json({ plates: [1, 2, 3] }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Print Cable clip on Voron" }));
    const composer = await screen.findByRole("dialog");
    expect(await within(composer).findByRole("radio", { name: /Plate 02/ })).toBeChecked();
  });

  it("keeps an open composer when its Model leaves the list", async () => {
    const app = renderLibrary("/?ready=any", {
      ...answers({ ready: aPrintablePage([clip]) }),
      "GET /api/v1/models/1": json(aModel({ files: [aRevision({ id: 7 })] })),
      "GET /api/v1/models/1/printer-files": json([]),
      "GET /api/v1/fleet/failed-destination": json(null),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Print Cable clip on Voron" }));
    await screen.findByRole("dialog");
    app.route(answers({ ready: aPrintablePage([vague]) }));
    await app.client.invalidateQueries({ queryKey: ["models", "printable"] });
    await screen.findByText("Lamp");
    expect(screen.queryByText("Rev 2 · Recommended")).not.toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeVisible();
  });
});
