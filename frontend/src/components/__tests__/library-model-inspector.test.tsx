/** Inline inspection shares real query/edit/session owners; keys must keep that command context. */
import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { LibraryModelInspector } from "@/components/library-model-inspector";
import { aModel, aModelListItem, aPrinter, aPrintJob, aRevision } from "@/test-support/factories";
import { aFleetRow, aFleetSummary, type FleetRow } from "@/test-support/fleet-summary";
import { json, renderApp, type RouteAnswer, type RouteTable } from "@/test-support/render";
import { queryClient, queryKeys } from "@/lib/query-client";
import type { PrinterRead } from "@/types";
import { NO_PREVIEWS } from "@/types/previews";

const file = aRevision({ id: 7, model_id: 1, gcode_revision_number: 1, is_recommended: true });
const model = aModel({ name: "Bracket", description: "Original description", files: [file] });
const printer = aPrinter({ id: 7, name: "Workshop" });
const SUMMARY = "GET /api/v1/fleet/summary";
const fleet = (...printers: PrinterRead[]): RouteTable => ({
  "GET /api/v1/printers": json(printers),
  [SUMMARY]: json(aFleetSummary(printers.map((item) => aFleetRow(item)))),
});
function setup(routes: RouteTable = {}, canWrite = true, motionLocked = false) {
  const onClose = vi.fn<() => void>();
  return {
    onClose,
    ...renderApp(
      <LibraryModelInspector
        id={1}
        open
        motionLocked={motionLocked}
        canWrite={canWrite}
        onClose={onClose}
      />,
      {
        routes: {
          "GET /api/v1/models/1": json(model),
          ...fleet(printer),
          ...routes,
        },
      },
    ),
  };
}
async function ready() {
  await screen.findByRole("heading", { name: "Bracket" });
  expect(
    await screen.findByRole("combobox", { name: "Printer for printing and logging" }),
  ).toBeEnabled();
}
// Load the real lazy module before assertions, outside their DOM polling budget.
beforeAll(async () => {
  await import("@/components/library-model-inspector-content");
});
beforeEach(() => window.localStorage.clear());
afterEach(() => queryClient.setQueryDefaults(queryKeys.fleetSummary, {}));

describe("Library model inspector", () => {
  it("mounts the interactive details after the opening motion settles", async () => {
    const app = setup({}, true, true);
    await screen.findByRole("heading", { name: "Bracket" });
    expect(screen.queryByRole("region", { name: "Print this revision" })).not.toBeInTheDocument();

    app.rerender(<LibraryModelInspector id={1} open canWrite onClose={app.onClose} />);

    expect(await screen.findByRole("region", { name: "Print this revision" })).toBeVisible();
  });

  it("keeps a cover out of the opening placeholder", async () => {
    const cover = "/api/v1/models/1/cover/content";
    renderApp(
      <LibraryModelInspector
        id={1}
        open
        motionLocked
        summary={aModelListItem({ name: model.name, thumbnail_url: cover })}
        canWrite
        onClose={vi.fn<() => void>()}
      />,
      { routes: { "GET /api/v1/models/1": json(aModel({ ...model, thumbnail_url: cover })) } },
    );

    await screen.findByRole("heading", { name: "Bracket" });

    const loading = screen.getByRole("complementary", { name: "Model details" });
    expect(loading.querySelector(".library-inspector-preview")).toBeVisible();
    expect(loading.querySelector("img")).toBeNull();
  });

  it("renders a Markdown description in the inspector", async () => {
    setup({
      "GET /api/v1/models/1": json(
        aModel({ ...model, description: "### Assembly\n\nUse **two** clips." }),
      ),
    });
    expect(await screen.findByRole("heading", { name: "Assembly" })).toBeVisible();
    expect(screen.getByText("two").tagName).toBe("STRONG");
  });

  it("shows delivery actions for the displayed revision", async () => {
    const longLabel = "WallMount".repeat(12);
    setup({
      "GET /api/v1/models/1": json(
        aModel({ ...model, files: [{ ...file, revision_label: longLabel }] }),
      ),
    });
    await ready();
    const print = within(screen.getByRole("region", { name: "Print this revision" }));
    expect(print.getByText(`Rev 1 · ${longLabel}`)).toBeVisible();
    expect(print.getByRole("button", { name: "Send to printer" })).toBeEnabled();
    expect(print.getByRole("button", { name: "Download G-code" })).toBeEnabled();
  });

  it("asks before a failed file goes to the printer chosen in the panel", async () => {
    const app = setup({
      "GET /api/v1/models/1/printer-files": json([]),
      "GET /api/v1/fleet/failed-destination": json({ printer: { id: 99, name: "Neptune 4" } }),
      "POST /api/v1/fleet/compatibility": json({
        file_id: file.id,
        requirements: [],
        nozzle_diameter_mm: null,
        printers: [],
      }),
      [`POST /api/v1/printers/${printer.id}/send`]: json(
        aPrintJob({ file_id: file.id, printer_id: printer.id }),
      ),
    });
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
    const composer = within(await screen.findByRole("dialog"));
    await composer.findByText("The last print of this file failed on Neptune 4.");
    expect(composer.getByRole("button", { name: "Destination" })).toHaveTextContent(printer.name);
    await userEvent.click(composer.getByRole("button", { name: "Send to printer" }));

    const review = within(await screen.findByRole("dialog", { name: "Use another printer?" }));
    const sent = () => app.requestsWithMethod("POST").filter(({ url }) => url.endsWith("/send"));
    expect(sent()).toHaveLength(0);
    await userEvent.click(review.getByRole("button", { name: "Use this printer" }));

    await waitFor(() => expect(sent()).toHaveLength(1));
  });

  describe("the printer it proposes", () => {
    const away = aPrinter({ id: 8, name: "Neptune 4", status: "offline", is_default: true });
    const stopped = aPrinter({ id: 9, name: "Voron", drain_mode: true });
    const composerRoutes: RouteTable = {
      "GET /api/v1/models/1/printer-files": json([]),
      "GET /api/v1/fleet/failed-destination": json(null),
    };
    const choice = () => screen.getByRole("combobox", { name: "Printer for printing and logging" });

    it("is a ready one before an offline default", async () => {
      setup({ ...composerRoutes, ...fleet(away, stopped, printer) });
      await ready();
      await waitFor(() => expect(choice()).toHaveDisplayValue("Workshop"));

      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

      const composer = within(await screen.findByRole("dialog"));
      const destination = await composer.findByRole("button", { name: "Destination" });
      await waitFor(() => expect(destination).toHaveTextContent("Workshop"));
    });

    it("is one that accepts the file", async () => {
      const binaryOnly = aPrinter({
        id: 10,
        name: "Binary only",
        is_default: true,
        capabilities: { ...printer.capabilities, accepted_print_formats: ["bgcode_binary"] },
      });
      setup(fleet(binaryOnly, printer));
      await ready();

      await waitFor(() => expect(choice()).toHaveDisplayValue("Workshop"));
    });

    it("is none when every printer is out of service", async () => {
      setup({ ...composerRoutes, ...fleet(away, stopped) });
      await ready();
      expect(choice()).toHaveDisplayValue("Choose printer");
      expect(within(choice()).getByRole("option", { name: "Neptune 4 · offline" })).toBeEnabled();
      expect(within(choice()).getByRole("option", { name: "Voron · No new jobs" })).toBeEnabled();

      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

      const composer = within(await screen.findByRole("dialog"));
      await composer.findByText("Choose a printer to continue.");
      expect(composer.getByRole("button", { name: "Send to printer" })).toBeDisabled();
    });

    it("stays the offline one someone chose", async () => {
      setup({ ...composerRoutes, ...fleet(away, printer) });
      await ready();
      await userEvent.selectOptions(choice(), "Neptune 4 · offline");

      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));

      const composer = within(await screen.findByRole("dialog"));
      const destination = await composer.findByRole("button", { name: "Destination" });
      await waitFor(() => expect(destination).toHaveTextContent("Neptune 4"));
    });

    describe("when the summary holds the default", () => {
      const main = aPrinter({ id: 12, name: "Atlas", is_default: true });
      const held = (hold: Partial<FleetRow>) =>
        json(aFleetSummary([aFleetRow(main, hold), aFleetRow(printer)]));
      const routes = (answer: RouteAnswer): RouteTable => ({
        ...composerRoutes,
        "GET /api/v1/printers": json([main, printer]),
        [SUMMARY]: answer,
      });
      const openComposer = async () => {
        await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
        const composer = within(await screen.findByRole("dialog"));
        return composer.findByRole("button", { name: "Destination" });
      };

      it.each([
        ["Remove the finished part", { pending_operator_release: true }],
        ["Maintenance", { maintenance: true }],
      ])("is the free one while the default says why it is not: %s", async (reason, hold) => {
        setup(routes(held(hold)));
        await ready();

        await waitFor(() => expect(choice()).toHaveDisplayValue("Workshop"));
        expect(within(choice()).getByRole("option", { name: `Atlas · ${reason}` })).toBeEnabled();
        const destination = await openComposer();
        await waitFor(() => expect(destination).toHaveTextContent("Workshop"));
      });

      it("is none until the summary arrives", async () => {
        const answer = Promise.withResolvers<Response>();
        setup(routes(() => answer.promise));
        await ready();
        expect(choice()).toHaveDisplayValue("Choose printer");
        const destination = await openComposer();

        answer.resolve(held({ maintenance: true }));

        await waitFor(() => expect(destination).toHaveTextContent("Workshop"));
      });

      it("is none when the summary could not be read", async () => {
        const app = setup(routes(json({ detail: "unavailable" }, 503)));
        await ready();
        await waitFor(() =>
          expect(app.client.getQueryState(queryKeys.fleetSummary)?.status).toBe("error"),
        );

        expect(choice()).toHaveDisplayValue("Choose printer");
        await userEvent.selectOptions(choice(), "Atlas");
        const destination = await openComposer();
        await waitFor(() => expect(destination).toHaveTextContent("Atlas"));
      });

      it("stays the held one someone chose", async () => {
        setup(routes(held({ maintenance: true })));
        await ready();
        await userEvent.selectOptions(
          choice(),
          await within(choice()).findByRole("option", { name: "Atlas · Maintenance" }),
        );

        const destination = await openComposer();

        await waitFor(() => expect(destination).toHaveTextContent("Atlas"));
      });

      it("leaves the dialog to decide while an old summary is being reread", async () => {
        queryClient.setQueryDefaults(queryKeys.fleetSummary, { staleTime: 0 });
        const answer = Promise.withResolvers<Response>();
        const app = setup(routes(held({})));
        await ready();
        await waitFor(() => expect(choice()).toHaveDisplayValue("Atlas"));
        app.route({ [SUMMARY]: () => answer.promise });
        act(() => void app.client.invalidateQueries({ queryKey: queryKeys.fleetSummary }));
        const destination = await openComposer();

        answer.resolve(held({ maintenance: true }));

        await waitFor(() => expect(destination).toHaveTextContent("Workshop"));
      });
    });

    it("does not move an open dialog when the printers refresh", async () => {
      const second = aPrinter({ id: 11, name: "Second" });
      const app = setup({ ...composerRoutes, ...fleet(printer, second) });
      await ready();
      await userEvent.click(screen.getByRole("button", { name: "Send to printer" }));
      const composer = within(await screen.findByRole("dialog"));
      const destination = await composer.findByRole("button", { name: "Destination" });
      await waitFor(() => expect(destination).toHaveTextContent("Workshop"));

      act(() =>
        app.client.setQueryData(queryKeys.printers, [{ ...printer, status: "offline" }, second]),
      );

      await composer.findByText(/offline/);
      expect(destination).toHaveTextContent("Workshop");
    });
  });

  it("offers download when there is no configured printer", async () => {
    setup({ "GET /api/v1/printers": json([]) });
    await screen.findByRole("heading", { name: "Bracket" });
    expect(screen.getByRole("button", { name: "Download G-code" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Send to printer" })).toBeNull();
  });

  it("leaves numeric keys to the native input owner", async () => {
    const app = setup();
    await ready();
    fireEvent.keyDown(window, { key: "1" });
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Printer for printing and logging" }), {
      key: "1",
    });
    await userEvent.click(screen.getByRole("button", { name: "Edit description" }));
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Description" }), { key: "1" });
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });

  it("allows download with read-only access", async () => {
    setup({}, false);
    const print = within(await screen.findByRole("region", { name: "Print this revision" }));

    expect(print.queryByRole("button", { name: "Send to printer" })).not.toBeInTheDocument();
    expect(print.getByRole("button", { name: "Download G-code" })).toBeEnabled();
    expect(screen.getByRole("link", { name: "Open page" })).toHaveAttribute("href", "/models/1");
  });

  for (const [label, status] of [
    ["a conflict", 412],
    ["an unknown outcome", 503],
  ] as const) {
    it(`requires explicit review after ${label}`, async () => {
      const app = setup({ "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, status) });
      await ready();
      await userEvent.click(screen.getByRole("button", { name: "Edit description" }));
      const text = screen.getByRole("textbox", { name: "Description" });
      await userEvent.clear(text);
      await userEvent.type(text, "My retained draft");
      await userEvent.click(screen.getByRole("button", { name: "Save" }));
      await screen.findByRole("button", { name: "Review latest version" });
      expect(text).toHaveValue("My retained draft");
      expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
      fireEvent.keyDown(text, { key: "Enter", ctrlKey: true });
      expect(app.requestsWithMethod("PATCH")).toHaveLength(1);
      app.route({
        "GET /api/v1/models/1": json({
          ...model,
          edit_version: 2,
          description: "Latest server description",
        }),
      });
      await userEvent.click(screen.getByRole("button", { name: "Review latest version" }));
      await screen.findByText("Latest server description");
      expect(text).toHaveValue("My retained draft");
      app.route({
        "PATCH /api/v1/models/1": (_url, init) => {
          expect(new Headers(init?.headers).get("If-Match")).toBe(
            `"model-1-e${model.edit_epoch}-v2"`,
          );
          return json({ ...model, edit_version: 3, description: "My retained draft" });
        },
      });
      await userEvent.click(
        screen.getByRole("button", { name: "Save my draft against this version" }),
      );
      await waitFor(() =>
        expect(screen.queryByRole("textbox", { name: "Description" })).not.toBeInTheDocument(),
      );
      expect(app.requestsWithMethod("PATCH")).toHaveLength(2);
      expect(JSON.parse(app.requestsWithMethod("PATCH")[1].body)).toEqual({
        description: "My retained draft",
      });
    });
  }

  it("adopts the latest description only after the explicit use-latest choice", async () => {
    const app = setup({ "PATCH /api/v1/models/1": json({ detail: "edit_conflict" }, 412) });
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "Edit description" }));
    const text = screen.getByRole("textbox", { name: "Description" });
    await userEvent.clear(text);
    await userEvent.type(text, "Draft");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("button", { name: "Review latest version" });
    app.route({
      "GET /api/v1/models/1": json({
        ...model,
        edit_version: 2,
        description: "Current saved description",
      }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Review latest version" }));
    await userEvent.click(await screen.findByRole("button", { name: "Use latest version" }));
    expect(text).toHaveValue("Current saved description");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  describe("panel motion", () => {
    const other = aModel({ id: 2, name: "Hinge", files: [] });
    const routes = {
      "GET /api/v1/models/2": json(other),
      "GET /api/v1/models/2/print-jobs": json([]),
    };
    // The panel leaves the accessibility tree once hidden, so find it by its id.
    const panel = () => {
      const element = document.getElementById("model-drawer");
      if (!element) throw new Error("the inspector panel is not mounted");
      return element;
    };

    it("opens immediately when reduced motion is preferred", () => {
      setup();
      expect(panel()).toHaveAttribute("data-state", "open");
    });

    it("releases keyboard ownership when closed", async () => {
      const app = setup();
      await ready();
      app.rerender(
        <LibraryModelInspector id={1} open={false} canWrite onClose={vi.fn<() => void>()} />,
      );
      expect(panel()).toHaveAttribute("data-state", "closed");
      expect(panel()).toHaveAttribute("inert");
    });

    it("hides once it has left", async () => {
      const app = setup();
      await ready();
      app.rerender(
        <LibraryModelInspector id={1} open={false} canWrite onClose={vi.fn<() => void>()} />,
      );
      await waitFor(() => expect(panel()).toHaveAttribute("hidden"));
    });

    it("takes no input while it leaves", async () => {
      const app = setup();
      await ready();
      app.rerender(
        <LibraryModelInspector id={1} open={false} canWrite onClose={vi.fn<() => void>()} />,
      );
      expect(panel()).toHaveAttribute("inert");
    });

    it("keeps the same panel when pointed at another model", async () => {
      const app = setup(routes);
      await ready();
      const before = panel();
      app.rerender(<LibraryModelInspector id={2} open canWrite onClose={vi.fn<() => void>()} />);
      await screen.findByRole("heading", { name: "Hinge" });
      expect(panel()).toBe(before);
      expect(panel()).toHaveAttribute("data-state", "open");
    });

    it("starts another model's details from the top", async () => {
      const app = setup(routes);
      await ready();
      const scroll = panel().querySelector<HTMLElement>(".library-inspector-scroll")!;
      scroll.scrollTop = 240;
      app.rerender(<LibraryModelInspector id={2} open canWrite onClose={vi.fn<() => void>()} />);
      await screen.findByRole("heading", { name: "Hinge" });
      expect(scroll.scrollTop).toBe(0);
    });
  });

  describe("while the panel opens", () => {
    const mesh = "/api/v1/files/9/viewer-mesh?v=compact";
    const stl = aRevision({
      id: 9,
      file_type: "stl",
      original_filename: "bracket.stl",
      viewer_mesh_url: mesh,
    });
    function opening(override: Parameters<typeof aModel>[0]) {
      const app = renderApp(
        <LibraryModelInspector id={1} open motionLocked canWrite onClose={vi.fn<() => void>()} />,
        {
          routes: {
            "GET /api/v1/models/1": json(aModel({ ...model, files: [stl, file], ...override })),
          },
        },
      );
      return {
        ...app,
        meshRequests: () => app.requests().filter((request) => request.url.includes(mesh)),
      };
    }

    it("downloads the compact mesh its preview opens on before the body mounts", async () => {
      const app = opening({});

      await screen.findByRole("heading", { name: "Bracket" });
      expect(app.meshRequests()).toHaveLength(1);
      expect(screen.queryByRole("region", { name: "Print this revision" })).not.toBeInTheDocument();
    });

    it("downloads no mesh when its preview opens on a photographed cover", async () => {
      const app = opening({
        thumbnail_url: "/api/v1/models/1/cover/content",
        previews: { ...NO_PREVIEWS, cover_image_kind: "photo" },
      });

      await screen.findByRole("heading", { name: "Bracket" });
      expect(app.meshRequests()).toEqual([]);
    });
  });
});
