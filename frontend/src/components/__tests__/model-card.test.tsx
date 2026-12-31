/*
 * The revision badge on a model card, when the user has renamed the revision.
 *
 * A card can show two different things about the same G-code: its *status*
 * (known-good, needs testing) and the user's own *label* ("0.2mm draft"). Those
 * are independent, and showing only one of them is the failure — a card that
 * displays the custom label alone hides that the revision was never verified,
 * which is exactly the information somebody about to print it needs.
 */
import { NO_PREVIEWS } from "@/types/previews";

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "@tanstack/react-router";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { ModelCard } from "@/components/model-card";
import { queryKeys } from "@/lib/query-client";
import { CARD_METRIC_STORAGE_KEY } from "@/lib/card-metrics";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { aCardRevision, aModel, aRevision } from "@/test-support/factories";
import type { ReactElement } from "react";
import type { RenderAppOptions } from "@/test-support/render";
import type { ModelListItem, PrintSummaryRead } from "@/types";

const model: ModelListItem = {
  edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  edit_version: 1,
  id: 1,
  name: "Cam Holder v4",
  slug: "cam-holder-v4",
  collection: null,
  collection_id: null,
  collection_label: null,
  source_url: null,
  effective_role: "admin",
  tags: [],
  thumbnail_url: null,
  previews: NO_PREVIEWS,
  file_count: 2,
  gcode_file_count: 1,
  mesh_file_id: null,
  bounding_box: null,
  printer_presence: [],
  updated_at: "2026-07-13T12:00:00Z",
  print_summary: null,
  recommended_revision_status: "needs_test",
  recommended_revision_label: "a",
  starred: false,
};

function printSummary(over: Partial<PrintSummaryRead> = {}): PrintSummaryRead {
  return {
    layer_height_mm: 0.2,
    estimated_time_s: 3600,
    filament_weight_g: 30,
    material_type: "PLA",
    slicer_name: "PrusaSlicer",
    ...over,
  };
}

function renderModelCard(element: ReactElement, options: RenderAppOptions = {}) {
  return renderApp(element, {
    ...options,
    routes: {
      "GET /api/v1/models/1": json(
        aModel({
          ...model,
          files: [
            aRevision({ revision_label: "a", revision_status: "needs_test", is_recommended: true }),
          ],
        }),
      ),
      "GET /api/v1/models/browse/card-revisions": json({
        items: [
          aCardRevision({
            revision_label: "a",
            revision_status: "needs_test",
            is_recommended: true,
          }),
        ],
      }),
      ...options.routes,
    },
  });
}
async function openCardMenu(name = model.name) {
  fireEvent.contextMenu(screen.getByRole("link", { name }));
  await screen.findByRole("menu");
}

/** The card in the app shell, which is what its star button talks through. */
function renderCard(over: Partial<ModelListItem> = {}, routes: RouteTable = {}) {
  return renderModelCard(<ModelCard model={{ ...model, ...over }} />, {
    routes: {
      "PUT /api/v1/models/1/star": json({ model_id: 1, starred: true }),
      "DELETE /api/v1/models/1/star": json({ model_id: 1, starred: false }),
      ...routes,
    },
  });
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function CardLocation() {
  const location = useLocation();
  return <output aria-label="Current card location">{location.pathname}</output>;
}

describe("ModelCard", () => {
  it("selects from the checkbox without opening the Model", async () => {
    const user = userEvent.setup();
    const onToggleSelect = vi.fn<(id: number, range?: boolean) => void>();
    renderModelCard(
      <>
        <ModelCard model={model} onToggleSelect={onToggleSelect} />
        <CardLocation />
      </>,
    );

    await user.click(screen.getByRole("checkbox", { name: "Select Cam Holder v4" }));
    expect(onToggleSelect).toHaveBeenCalledWith(1);
    expect(screen.getByLabelText("Current card location")).toHaveTextContent(/^\/$/);
    await user.click(screen.getByRole("link", { name: /Cam Holder v4/ }));
    expect(screen.getByLabelText("Current card location")).toHaveTextContent("/models/1");
  });

  it("opens the Model detail from its card", async () => {
    const user = userEvent.setup();
    renderModelCard(
      <>
        <ModelCard model={model} />
        <CardLocation />
      </>,
    );
    const link = screen.getByRole("link", { name: /Cam Holder v4/ });
    expect(link).toHaveAttribute("href", "/models/1");

    await user.click(link);

    expect(screen.getByLabelText("Current card location")).toHaveTextContent("/models/1");
  });

  it("shows a Model without G-code completely from its list row, without a detail read", async () => {
    const { requests } = renderCard({
      gcode_file_count: 0,
      bounding_box: { x_mm: 73, y_mm: 113, z_mm: 122 },
    });

    expect(screen.getByText("73 × 113 × 122 mm")).toBeVisible();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(requests().filter((request) => request.url.endsWith("/api/v1/models/1"))).toEqual([]);
  });

  it("keeps mesh-only cards out of the Model detail cache", () => {
    const { client } = renderCard({ gcode_file_count: 0 });
    expect(screen.getByText("No G-code yet")).toBeInTheDocument();
    expect(client.getQueryState(queryKeys.model(model.id))).toBeUndefined();
  });

  it("updates visible print metrics after a storage event", () => {
    renderCard({ print_summary: printSummary() });
    expect(screen.getByText("30 g")).toBeVisible();
    const key = CARD_METRIC_STORAGE_KEY;
    localStorage.setItem(key, JSON.stringify(["material", "slicer", "file_count"]));
    act(() => window.dispatchEvent(new StorageEvent("storage", { key })));
    expect(screen.getByText("PrusaSlicer")).toBeVisible();
    expect(screen.queryByText("30 g")).toBeNull();
  });

  it("shows a Model's G-code revision without reading its detail or print history", async () => {
    const { requests } = renderCard({ gcode_file_count: 1 });

    expect(await screen.findByText("Rev 1")).toBeVisible();
    expect(requests().map((request) => request.url)).toEqual([
      "/api/v1/models/browse/card-revisions?model_id=1",
    ]);
  });

  it("costs one request for a screen of cards, however many show G-code", async () => {
    const models = Array.from({ length: 40 }, (_, index) => ({ ...model, id: index + 1 }));
    const { requests } = renderApp(
      <>
        {models.map((item) => (
          <ModelCard key={item.id} model={item} />
        ))}
      </>,
      {
        routes: {
          "GET /api/v1/models/browse/card-revisions": json({
            items: models.map((item) => aCardRevision({ model_id: item.id })),
          }),
        },
      },
    );
    await act(() => new Promise((resolve) => setTimeout(resolve, 250)));

    expect(requests()).toHaveLength(1);
    expect(screen.getAllByText("Rev 1")).toHaveLength(40);
  });

  it("reports the Model whose full page is about to open", async () => {
    const user = userEvent.setup();
    const onIntent = vi.fn<(id: number | null) => void>();
    renderModelCard(<ModelCard model={model} onIntent={onIntent} onInspect={() => {}} />);
    const fullPage = screen.getByRole("link", { name: "Open full page" });

    await user.hover(fullPage);
    expect(onIntent).toHaveBeenLastCalledWith(1);
    await user.unhover(fullPage);
    expect(onIntent).toHaveBeenLastCalledWith(null);
  });

  it("returns focus to the original card link after its first keyboard menu", async () => {
    const user = userEvent.setup();
    renderCard({ gcode_file_count: 0 });
    const opener = screen.getByRole("link", { name: model.name });
    opener.focus();
    await user.keyboard("{Shift>}{F10}{/Shift}");
    const item = await screen.findByRole("menuitem", { name: "Open page" });
    await waitFor(() => expect(item).toHaveFocus());
    await user.keyboard("{Escape}");
    expect(opener).toHaveFocus();
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  });

  it("does not convert on hover", async () => {
    const user = userEvent.setup();
    const { requests } = renderCard({ mesh_file_id: 7 });

    await user.hover(screen.getByText("Cam Holder v4"));

    expect(requests().filter((request) => request.url.includes("/stl"))).toEqual([]);
  });
  describe("open intent", () => {
    it("reports the Model under the pointer", async () => {
      const user = userEvent.setup();
      const onIntent = vi.fn<(id: number | null) => void>();
      renderModelCard(<ModelCard model={model} onIntent={onIntent} />);

      await user.hover(screen.getByRole("link", { name: /Cam Holder v4/ }));

      expect(onIntent).toHaveBeenLastCalledWith(1);
    });

    it("ignores a card that scrolls under a still pointer", () => {
      const onIntent = vi.fn<(id: number | null) => void>();
      renderModelCard(<ModelCard model={model} onIntent={onIntent} />);
      const link = screen.getByRole("link", { name: /Cam Holder v4/ });

      // A scroll stopping under the cursor enters the card without moving it.
      fireEvent.pointerEnter(link);
      expect(onIntent).not.toHaveBeenCalled();

      fireEvent.pointerMove(link);
      expect(onIntent).toHaveBeenLastCalledWith(1);
    });

    it("reports that the pointer left", async () => {
      const user = userEvent.setup();
      const onIntent = vi.fn<(id: number | null) => void>();
      renderModelCard(<ModelCard model={model} onIntent={onIntent} />);
      const link = screen.getByRole("link", { name: /Cam Holder v4/ });
      await user.hover(link);

      await user.unhover(link);

      expect(onIntent).toHaveBeenLastCalledWith(null);
    });

    it("reports the Model that receives keyboard focus", async () => {
      const user = userEvent.setup();
      const onIntent = vi.fn<(id: number | null) => void>();
      renderModelCard(<ModelCard model={model} onIntent={onIntent} />);

      await user.tab();
      while (document.activeElement?.getAttribute("href") !== "/models/1") await user.tab();

      expect(onIntent).toHaveBeenCalledWith(1);
    });

    it("reports the Model under the pointer on its thumbnail", async () => {
      const user = userEvent.setup();
      const onIntent = vi.fn<(id: number | null) => void>();
      const { container } = renderApp(<ModelCard model={model} onIntent={onIntent} />);

      await user.hover(container.querySelector("[data-model-preview]")!);

      expect(onIntent).toHaveBeenLastCalledWith(1);
    });

    it("stays silent while cards are being selected", async () => {
      const user = userEvent.setup();
      const onIntent = vi.fn<(id: number | null) => void>();
      renderModelCard(<ModelCard model={model} selectable onIntent={onIntent} />);

      await user.hover(screen.getByRole("link", { name: /Cam Holder v4/ }));

      expect(onIntent).not.toHaveBeenCalledWith(1);
    });
  });

  it("opens inline inspection while retaining its native full-page fallback", async () => {
    const onInspect = vi.fn<(id: number, opener: HTMLElement) => void>();
    renderModelCard(
      <>
        <ModelCard model={model} onInspect={onInspect} />
        <CardLocation />
      </>,
    );
    const link = screen.getByRole("link", { name: model.name });
    await userEvent.click(link);
    expect(onInspect).toHaveBeenCalledWith(model.id, link);
    expect(screen.getByLabelText("Current card location")).toHaveTextContent(/^\/$/);
    expect(link).toHaveAttribute("href", "/models/1");
  });

  describe("library entry", () => {
    it("exposes one position anchor for the Model", () => {
      const { container } = renderCard();

      expect(container.querySelectorAll('[data-library-entry="/models/1"]')).toHaveLength(1);
      expect(screen.getAllByRole("link", { name: model.name })).toHaveLength(1);
    });

    it("opens the Model from its thumbnail", async () => {
      const user = userEvent.setup();
      const { container } = renderModelCard(
        <>
          <ModelCard model={model} />
          <CardLocation />
        </>,
      );

      await user.click(container.querySelector("[data-model-preview]")!);

      expect(screen.getByLabelText("Current card location")).toHaveTextContent("/models/1");
    });

    it("toggles selection from its thumbnail while selecting", async () => {
      const user = userEvent.setup();
      const onToggleSelect = vi.fn<(id: number, range?: boolean) => void>();
      const { container } = renderModelCard(
        <ModelCard model={model} selectable onToggleSelect={onToggleSelect} />,
      );

      await user.click(container.querySelector("[data-model-preview]")!);

      expect(onToggleSelect).toHaveBeenCalledWith(1, false);
    });
  });

  describe("quick tag access", () => {
    it("offers adding tags on an editable untagged card", async () => {
      renderModelCard(
        <ModelCard model={model} onEditTags={vi.fn<(item: ModelListItem) => void>()} />,
      );

      await openCardMenu();
      expect(screen.getByRole("menuitem", { name: "Add tags to Cam Holder v4" })).toBeVisible();
    });

    it("offers editing tags when the card already has one", async () => {
      renderModelCard(
        <ModelCard
          model={{ ...model, tags: ["Workshop"] }}
          onEditTags={vi.fn<(item: ModelListItem) => void>()}
        />,
      );

      await openCardMenu();
      expect(screen.getByRole("menuitem", { name: "Edit tags for Cam Holder v4" })).toBeVisible();
    });

    it("hides tag editing from a view-only card", async () => {
      renderModelCard(
        <ModelCard
          model={{ ...model, effective_role: "view" }}
          onEditTags={vi.fn<(item: ModelListItem) => void>()}
        />,
      );

      await openCardMenu();
      expect(screen.queryByRole("menuitem", { name: /tags (to|for) Cam Holder v4/ })).toBeNull();
    });
  });

  it("shows revision status alongside a custom revision label", () => {
    // The card links to the model detail route, so it needs a real router.
    // `thumbnail_url: null` keeps the thumbnail hook from touching the network.
    renderModelCard(<ModelCard model={model} />);

    expect(screen.getByLabelText("Revision status: Needs test; label: a")).toHaveTextContent(
      "Needs test",
    );
    expect(screen.getByTitle("a")).toBeVisible();
  });
  describe("the metrics on the face of the card", () => {
    it("shows the layer height the slicer recorded", () => {
      // The grid is scanned, not read: these three numbers are what a user
      // compares between cards without opening either.
      renderCard({ print_summary: printSummary({ layer_height_mm: 0.2 }) });

      expect(screen.getByText("0.20 mm")).toBeInTheDocument();
    });

    it("shows a long print time in hours rather than seconds", () => {
      // Seconds are unreadable at a glance, which is the only way this is read.
      renderCard({ print_summary: printSummary({ estimated_time_s: 5400 }) });

      expect(screen.getByText("1h 30m")).toBeInTheDocument();
    });

    it("drops the hours from a print under an hour", () => {
      renderCard({ print_summary: printSummary({ estimated_time_s: 900 }) });

      expect(screen.getByText("15m 0s")).toBeInTheDocument();
    });

    it("shows the filament weight", () => {
      renderCard({ print_summary: printSummary({ filament_weight_g: 42.4 }) });

      expect(screen.getByText("42.4 g")).toBeInTheDocument();
    });

    it("labels figures the slicer never recorded", () => {
      // No figure should imply a measured zero or a fabricated estimate.
      renderCard({ print_summary: null });

      expect(screen.getByText("Not recorded")).toBeVisible();
    });

    it("shows the metrics the user chose instead of the defaults", () => {
      // The choice is per-browser, and the abbreviations are the only place it
      // shows — the default set has no slicer column at all.
      window.localStorage.setItem(
        "printstash.card.metrics",
        JSON.stringify(["material", "slicer", "file_count"]),
      );

      renderCard({ print_summary: printSummary({ material_type: "PETG" }) });

      expect(screen.getByLabelText("SLR: PrusaSlicer")).toBeVisible();
    });
  });

  describe("favouriting from the grid", () => {
    it("stars the model", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderCard();

      await openCardMenu();
      await user.click(screen.getByRole("menuitem", { name: "Add Cam Holder v4 to favorites" }));

      await waitFor(() =>
        expect(requestsWithMethod("PUT").some((call) => call.url.endsWith("/star"))).toBe(true),
      );
    });

    it("lights the star before the server answers", async () => {
      const user = userEvent.setup();
      const pending = Promise.withResolvers<Response>();
      renderCard({}, { "PUT /api/v1/models/1/star": () => pending.promise });

      await openCardMenu();
      await user.click(screen.getByRole("menuitem", { name: "Add Cam Holder v4 to favorites" }));

      await openCardMenu();
      expect(
        screen.getByRole("menuitem", { name: "Remove Cam Holder v4 from favorites" }),
      ).toBeDisabled();
      await act(async () => pending.resolve(json({ model_id: 1, starred: true })));
    });

    it("puts the star back when the server refuses", async () => {
      // A star left lit over a favourite that was never saved is a lie the user
      // only discovers on their next visit.
      const user = userEvent.setup();
      renderCard({}, { "PUT /api/v1/models/1/star": json({ detail: "forbidden" }, 403) });

      await openCardMenu();
      await user.click(screen.getByRole("menuitem", { name: "Add Cam Holder v4 to favorites" }));

      await openCardMenu();
      await waitFor(() =>
        expect(
          screen.getByRole("menuitem", { name: "Add Cam Holder v4 to favorites" }),
        ).toBeInTheDocument(),
      );
    });

    it("unstars a model that was already a favourite", async () => {
      const user = userEvent.setup();
      const { requestsWithMethod } = renderCard({ starred: true });

      await openCardMenu();
      await user.click(
        screen.getByRole("menuitem", { name: "Remove Cam Holder v4 from favorites" }),
      );

      await waitFor(() =>
        expect(requestsWithMethod("DELETE").some((call) => call.url.endsWith("/star"))).toBe(true),
      );
    });
  });
});

describe("localized model card", () => {
  it("localizes card metric presentation", () => {
    localStorage.setItem("printstash.locale", "es");
    localStorage.setItem(
      "printstash.card.metrics",
      JSON.stringify(["layer_height", "material", "file_count"]),
    );
    renderModelCard(
      <ModelCard model={{ ...model, name: "Files", print_summary: printSummary() }} />,
      {
        locale: "es",
      },
    );
    expect(screen.getByText("Files", { exact: true })).toBeVisible();
    expect(screen.getByLabelText("CAPA: 0,20 mm")).toBeVisible();
    expect(screen.getByLabelText("ARCH: 2")).toBeVisible();
    expect(screen.getByText("0,20 mm", { exact: true })).toBeVisible();
    expect(screen.getByText("PLA", { exact: true })).toBeVisible();
  });
  it("localizes card actions while preserving the model name", async () => {
    localStorage.setItem("printstash.locale", "es");
    renderModelCard(
      <ModelCard
        model={{ ...model, name: "Files" }}
        onEditTags={vi.fn<(item: ModelListItem) => void>()}
      />,
      { locale: "es" },
    );
    await openCardMenu("Files");
    expect(screen.getByRole("menuitem", { name: "Añadir Files a favoritos" })).toBeVisible();
    expect(screen.getByRole("menuitem", { name: "Añadir etiquetas a Files" })).toBeVisible();
  });
});

describe("similarity badge", () => {
  it("shows only the count provided for this Model", () => {
    renderCard({ similarity: { open_candidates: 3, confirmed: 2 } });
    expect(screen.getByText("3 similar to review")).toBeVisible();
  });
  it("omits an empty candidate badge", () => {
    renderCard({ similarity: { open_candidates: 0, confirmed: 2 } });
    expect(screen.queryByText(/similar to review/)).not.toBeInTheDocument();
  });
});

describe("OpenDesign Model card facts", () => {
  it("keeps the preview corner quiet when no revision status is known", () => {
    renderCard({ recommended_revision_status: null, recommended_revision_label: null });
    expect(screen.queryByText("No revision status")).not.toBeInTheDocument();
    expect(screen.queryByText("No G-code")).not.toBeInTheDocument();
  });
  it("displays readable stems with the original name as a tooltip", () => {
    renderCard({ name: "skadis_container" });
    expect(screen.getByRole("heading", { level: 3, name: "skadis container" })).toHaveAttribute(
      "title",
      "skadis_container",
    );
  });
  it.each(["Clip A+B", "PLA+ 100% infill", "50%20off", "A+B", "Two  spaces"])(
    "displays the literal characters of %j",
    (name) => {
      renderCard({ name });
      const heading = screen.getByTitle(name, { exact: true, normalizer: (text) => text });
      expect(heading.textContent).toBe(name);
    },
  );
  it("keeps the full tag set in the card's edit action", async () => {
    const tag = "An intentionally long library tag that exceeds a narrow card";
    const onEditTags = vi.fn<(item: ModelListItem) => void>();
    renderModelCard(<ModelCard model={{ ...model, tags: [tag] }} onEditTags={onEditTags} />);
    await openCardMenu();
    await userEvent.click(screen.getByRole("menuitem", { name: "Edit tags for Cam Holder v4" }));
    expect(onEditTags).toHaveBeenCalledWith(expect.objectContaining({ tags: [tag] }));
  });

  it("mounts the preview gallery only when it is opened", async () => {
    const user = userEvent.setup();
    // jsdom has no scrolling; the gallery strip keeps its selected view in sight.
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      value: () => undefined,
    });
    onTestFinished(() => {
      Reflect.deleteProperty(Element.prototype, "scrollIntoView");
    });
    renderCard({
      thumbnail_url: "/cover",
      previews: {
        kind: "artifact",
        cover_camera: "unknown",
        file_id: 3,
        state: "ready",
        reason: null,
        published: {
          profile: "orbit",
          manifest_url: "/m",
          views: [
            { id: "orbit-0", role: "orbit", url: "/m/orbit-0" },
            { id: "orbit-1", role: "orbit", url: "/m/orbit-1" },
          ],
        },
      },
    });
    // A grid mounts a card per Model as it scrolls; none carries a closed dialog.
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Model views" }));
    expect(await screen.findByRole("dialog", { name: "Model views" })).toBeVisible();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("renders again only when its own props change", () => {
    // Rendering reads the Model's id; comparing props for a skipped render does not.
    let reads = 0;
    const base = { ...model, gcode_file_count: 0 };
    const counted: ModelListItem = {
      ...base,
      get id() {
        reads += 1;
        return base.id;
      },
    };
    const onEditTags = vi.fn<(model: ModelListItem) => void>();
    function Grid({ tick, selected }: { tick: number; selected: boolean }) {
      return (
        <div data-tick={tick}>
          <ModelCard model={counted} selected={selected} onEditTags={onEditTags} />
        </div>
      );
    }
    const app = renderModelCard(<Grid tick={0} selected={false} />);
    const mounted = reads;
    app.rerender(<Grid tick={1} selected={false} />);
    expect(reads).toBe(mounted);
    app.rerender(<Grid tick={2} selected />);
    expect(reads).toBeGreaterThan(mounted);
  });
});
