/** Cards expose real revision evidence and commands, without treating unavailable history as empty. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { ModelCardRevision } from "@/components/model-card-revision";
import { queryKeys } from "@/lib/query-client";
import { aCardRevision, aModel, aModelListItem, aRevision } from "@/test-support/factories";
import { json, memberSession, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { ModelListItem } from "@/types";
import type { CardRevision } from "@/types/library-browse";

const recommended = aRevision({
  id: 7,
  version: 4,
  gcode_revision_number: 2,
  revision_label: "Fine",
  is_recommended: true,
});
const detail = aModel({
  files: [recommended, aRevision({ id: 8, version: 5, gcode_revision_number: 3 })],
});
const shown = aCardRevision({
  file_id: 7,
  original_filename: "fine.gcode",
  revision_number: 2,
  revision_label: "Fine",
  is_recommended: true,
});
function renderRevision(
  revision: CardRevision | null | "unread" = shown,
  {
    model,
    onIntent,
    ...options
  }: RenderAppOptions & {
    model?: Partial<ModelListItem>;
    onIntent?: (id: number | null) => void;
  } = {},
) {
  return renderApp(
    <ModelCardRevision
      model={aModelListItem({ gcode_file_count: 2, effective_role: "edit", ...model })}
      shown={revision === "unread" ? undefined : revision}
      onIntent={onIntent}
      status={null}
      statusLabel={null}
      dimensions="166 × 166 × 1 mm"
    >
      <span>30m</span>
    </ModelCardRevision>,
    {
      ...options,
      routes: {
        "GET /api/v1/models/1": json(detail),
        "GET /api/v1/models/1/printer-files": json([]),
        "GET /api/v1/printers": json([]),
        ...options.routes,
      },
    },
  );
}
const reads = (app: ReturnType<typeof renderRevision>, path: string) =>
  app.requests().filter((request) => request.url.endsWith(path)).length;
const print = () => screen.getByRole("button", { name: "Print Rev 2" });
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("ModelCardRevision", () => {
  it("displays the recommended revision number rather than its custom label", () => {
    renderRevision();
    expect(screen.getByText("Rev 2")).toHaveAttribute("title", "Fine");
    expect(print()).toBeVisible();
    expect(screen.getByRole("button", { name: "Download Rev 2" })).toBeEnabled();
  });
  it("summarizes the outcomes of the displayed revision", () => {
    renderRevision({
      ...shown,
      outcomes: [
        { state: "completed", printer_name: "Workshop", count: 120 },
        { state: "failed", printer_name: "Garage", count: 1 },
        { state: "cancelled", printer_name: "Garage", count: 2 },
        { state: "printing", printer_name: "Attic", count: 1 },
      ],
    });
    expect(
      screen.getByTitle(
        "OK 120× on Workshop · Failed 1× on Garage · Cancelled 2× on Garage · In progress 1× on Attic",
      ),
    ).toBeVisible();
  });
  it("shows an empty print history only after it is confirmed", () => {
    const app = renderRevision("unread");
    expect(screen.getByTitle("Print results not available")).toBeVisible();
    expect(screen.queryByTitle("Not printed yet")).not.toBeInTheDocument();
    app.unmount();

    renderRevision({ ...shown, outcomes: [] });
    expect(screen.getByTitle("Not printed yet")).toBeVisible();
  });
  it("keeps withheld print history distinct from an unprinted revision", () => {
    renderRevision({ ...shown, outcomes: null }, { auth: memberSession() });
    expect(screen.getByTitle("Print results not available")).toBeVisible();
    expect(screen.queryByTitle("Not printed yet")).not.toBeInTheDocument();
  });
  it("offers a member the download but not the print", () => {
    const app = renderRevision(shown, { auth: memberSession() });
    expect(print()).toBeDisabled();
    expect(screen.getByRole("button", { name: "Download Rev 2" })).toBeEnabled();
    expect(app.requests()).toEqual([]);
  });
  it("disables print for a read-only model", () => {
    renderRevision(shown, { model: { effective_role: "view" } });
    expect(print()).toBeDisabled();
  });
  it("downloads the displayed revision through authenticated transport", async () => {
    const clicked: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
      function (this: HTMLAnchorElement) {
        clicked.push(this.download);
      },
    );
    vi.stubGlobal(
      "URL",
      class extends URL {
        static createObjectURL() {
          return "blob:revision";
        }
        static revokeObjectURL() {}
      },
    );
    const app = renderRevision(shown, {
      routes: { "GET /api/v1/files/7/download": new Response(";G-code") },
    });
    await userEvent.click(screen.getByRole("button", { name: "Download Rev 2" }));
    await waitFor(() => expect(clicked).toEqual(["fine.gcode"]));
    expect(app.requests().map((request) => request.url)).toEqual([
      expect.stringContaining("/files/7/download"),
    ]);
  });
  it("reports a failed download without disabling a retry", async () => {
    renderRevision(shown, {
      routes: { "GET /api/v1/files/7/download": json({ detail: "File unavailable" }, 503) },
    });
    await userEvent.click(screen.getByRole("button", { name: "Download Rev 2" }));
    expect(
      await screen.findByText("The server had a problem. Try again in a moment."),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Download Rev 2" })).toBeEnabled();
  });
  it("states the absence of G-code to assistive technology without a visible revision line", () => {
    renderRevision(null);
    expect(screen.getByText("No G-code yet")).toHaveClass("sr-only");
    expect(screen.queryByText(/^Rev /)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Print|Download/ })).not.toBeInTheDocument();
  });
  it("aligns each card's metadata footer", () => {
    renderRevision(null);
    expect(screen.getByText("166 × 166 × 1 mm")).toBeVisible();
    expect(document.querySelector(".library-card-meta time")).toHaveAttribute("dateTime");
  });
  it("does not invent a recommended revision when none is designated", () => {
    renderRevision(aCardRevision({ file_id: 9, revision_number: 3 }));
    expect(screen.getByText("Rev 3")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Print/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download Rev 3" })).toBeEnabled();
  });
  it("takes its final height at once when the list row has no G-code", () => {
    const app = renderRevision("unread", { model: { gcode_file_count: 0 } });
    expect(screen.queryByText("Revision")).not.toBeInTheDocument();
    expect(screen.queryByTitle("Print results not available")).not.toBeInTheDocument();
    expect(document.querySelector(".library-card-meta")).toBeInTheDocument();
    expect(app.client.getQueryCache().getAll()).toEqual([]);
  });
  it("reserves the revision lines before the revision loads when the list row has G-code", () => {
    renderRevision("unread");
    expect(screen.getByText("Revision")).toBeVisible();
    expect(screen.getByText("30m")).toBeVisible();
  });
});

describe("printing from a card", () => {
  beforeAll(() => import("@/components/model-detail/send-to-buttons"), 30_000);

  it("reads the Model and its printer files only once printing is asked for", async () => {
    const app = renderRevision();
    expect(app.requests()).toEqual([]);

    await userEvent.click(print());

    expect(await screen.findByRole("dialog")).toHaveTextContent("Rev 2");
    expect(reads(app, "/models/1")).toBe(1);
    expect(reads(app, "/printer-files")).toBe(1);
  });
  it("shows that it is preparing on a slow connection, then opens", async () => {
    const pending = Promise.withResolvers<Response>();
    renderRevision(shown, { routes: { "GET /api/v1/models/1": () => pending.promise } });

    await userEvent.click(print());

    expect(print()).toHaveAttribute("aria-busy", "true");
    expect(print()).toHaveFocus();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    pending.resolve(json(detail));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(document.querySelector("[aria-busy]")).toBeNull();
  });
  it("asks for the Model once however often a waiting reader clicks", async () => {
    const pending = Promise.withResolvers<Response>();
    const app = renderRevision(shown, {
      routes: { "GET /api/v1/models/1": () => pending.promise },
    });

    await userEvent.click(print());
    await userEvent.click(print());

    expect(reads(app, "/models/1")).toBe(1);
  });
  it("reports a failed read and opens on the next try", async () => {
    const app = renderRevision(shown, {
      routes: { "GET /api/v1/models/1": json({ detail: "Model unavailable" }, 503) },
    });
    await userEvent.click(print());
    expect(
      await screen.findByText(
        "The server had a problem. Try again in a moment.",
        {},
        { timeout: 4000 },
      ),
    ).toBeVisible();
    await waitFor(() => expect(print()).not.toHaveAttribute("aria-busy"));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    app.route({ "GET /api/v1/models/1": json(detail) });
    await userEvent.click(print());

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });
  it("opens without a read when the Model is already known", async () => {
    const app = renderRevision(shown, { seed: [[queryKeys.model(1), detail]] });

    await userEvent.click(print());

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(reads(app, "/models/1")).toBe(0);
  });
  it("reads the Model again when the known one predates the displayed revision", async () => {
    const app = renderRevision(shown, {
      seed: [[queryKeys.model(1), aModel({ files: [aRevision({ id: 3 })] })]],
    });

    await userEvent.click(print());

    expect(await screen.findByRole("dialog")).toHaveTextContent("Rev 2");
    expect(reads(app, "/models/1")).toBe(1);
  });
  it("reports the intent to print so the Model can be read ahead", async () => {
    const onIntent = vi.fn<(id: number | null) => void>();
    renderRevision(shown, { onIntent });

    await userEvent.hover(print());
    expect(onIntent).toHaveBeenLastCalledWith(1);
    await userEvent.unhover(print());
    expect(onIntent).toHaveBeenLastCalledWith(null);
  });
});
