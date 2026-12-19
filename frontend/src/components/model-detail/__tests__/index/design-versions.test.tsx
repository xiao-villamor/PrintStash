/*
 * Design Versions on the Model page.
 *
 * Three promises are tested here. What a page shows, previews and prints
 * belongs to one version, the inspected one, and never another version's
 * G-code. The active version changes only through an explicit, confirmed
 * activation. A new version never becomes active by being uploaded.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "@tanstack/react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ModelDetail } from "@/components/model-detail";
import { NewVersionDialog } from "@/components/model-detail/design-versions/new-version-dialog";
import { queryKeys } from "@/lib/query-client";
import { aCollection, aModel, aRevision } from "@/test-support/factories";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import { similarityStatus } from "@/test-support/similarity";
import type { DesignVersionPage, DesignVersionRead, FileRead, ModelRead } from "@/types";

function aVersion(number: number, over: Partial<DesignVersionRead> = {}): DesignVersionRead {
  return {
    id: number * 10,
    model_id: 1,
    number,
    label: null,
    notes: null,
    origin: number === 1 ? "migrated" : "created",
    created_at: "2026-12-01T00:00:00Z",
    created_by: null,
    created_by_name: null,
    archived_at: null,
    is_active: false,
    parents: number === 1 ? [] : [{ id: (number - 1) * 10, number: number - 1 }],
    file_count: 1,
    gcode_count: 1,
    primary_file_id: number * 100,
    recommended_file_id: number * 100 + 1,
    prints: { completed: 0, failed: 0, last_printed_at: null },
    estimated_filament_g: null,
    estimated_time_s: null,
    dimensions: null,
    ...over,
  };
}

function filesOf(version: number): FileRead[] {
  return [
    aRevision({
      id: version * 100,
      original_filename: `mount_v${version}.stl`,
      file_type: "stl",
      design_version_id: version * 10,
    }),
    aRevision({
      id: version * 100 + 1,
      original_filename: `mount_v${version}.gcode`,
      design_version_id: version * 10,
      is_recommended: true,
      gcode_revision_number: 1,
    }),
  ];
}

const v1 = aVersion(1, { label: "Original design", is_active: true });
const v2 = aVersion(2, {
  label: "Lightweight braces",
  notes: "Cut openings in both braces.",
  prints: { completed: 3, failed: 1, last_printed_at: null },
  estimated_filament_g: 46,
});
const v3 = aVersion(3, { label: "Lens opening", gcode_count: 0, recommended_file_id: null });

function page(versions: DesignVersionRead[], activeId: number): DesignVersionPage {
  return {
    model_id: 1,
    active_design_version_id: activeId,
    total: versions.length,
    items: [...versions]
      .sort((a, b) => b.number - a.number)
      .map((version) => ({ ...version, is_active: version.id === activeId })),
    next_before: null,
  };
}

const detailModel = aModel({
  name: "Camera mount",
  files: [...filesOf(1), ...filesOf(2), filesOf(3)[0]],
  active_design_version_id: 10,
  design_version_count: 3,
});

function Location() {
  const location = useLocation();
  return <output aria-label="Location">{location.pathname + location.searchStr}</output>;
}

function renderDetail(
  options: RenderAppOptions & { model?: ModelRead; history?: DesignVersionPage } = {},
) {
  const { model = detailModel, history = page([v1, v2, v3], 10), routes = {}, ...rest } = options;
  return renderApp(
    <>
      <ModelDetail model={model} />
      <Location />
    </>,
    {
      at: "/models/1",
      seed: [
        [queryKeys.tags, []],
        [queryKeys.printers, []],
      ],
      routes: {
        "GET /api/v1/models/1/design-versions": json(history),
        "GET /api/v1/models/1": json(model),
        "GET /api/v1/models/1/print-jobs": json([]),
        "GET /api/v1/models/1/related-profiles": json({ items: [], has_more: false }),
        "GET /api/v1/models/1/artifact-outcomes": json([]),
        "GET /api/v1/models/1/printer-files": json([]),
        "GET /api/v1/models/1/provenance": json({ edit_version: 1, sources: [] }),
        "GET /api/v1/printers": json([]),
        ...collectionTreeRoutes([aCollection()]),
        "GET /api/v1/tags": json([]),
        "GET /api/v1/similarity/status": json(similarityStatus()),
        "GET /api/v1/similarity/candidates": json({ items: [], next_cursor: null }),
        ...routes,
      },
      ...rest,
    },
  );
}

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

describe("Design Versions on the Model page", () => {
  it("opens on the active version with only its files", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files" });

    const selector = await screen.findByRole("combobox", { name: "Design version" });
    expect(selector).toHaveDisplayValue("v1 · Original design");
    expect(screen.getByRole("button", { name: "Show the active version, v1" })).toHaveTextContent(
      "Active · v1",
    );
    await user.click(screen.getByRole("button", { name: "Files in v1" }));

    expect(await screen.findByRole("article", { name: "mount_v1.stl" })).toBeInTheDocument();
    expect(screen.queryByText("mount_v2.stl")).toBeNull();
  });

  it("follows ?version= to inspect another version without activating it", async () => {
    renderDetail({ at: "/models/1?tab=revisions&version=2" });

    expect(await screen.findByRole("heading", { name: "v2 · Lightweight braces" })).toBeVisible();
    expect(screen.getByText("You are viewing v2. Cards and quick print use v1.")).toBeVisible();
    expect(await screen.findAllByText("mount_v2.gcode")).not.toHaveLength(0);
    expect(screen.queryByText("mount_v1.gcode")).toBeNull();
  });

  it("draws the graph over the rows, so a highlighted row never hides it", async () => {
    renderDetail({ at: "/models/1?tab=files" });

    const history = await screen.findByRole("list", { name: "Design history" });
    const graph = history.parentElement?.querySelector("svg");
    if (!graph) throw new Error("history graph missing");
    expect(history.compareDocumentPosition(graph) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("leaves room for each version's name however many branches are open", async () => {
    // Twelve versions branch from v1, so twelve lanes are open at once.
    const branches = Array.from({ length: 12 }, (_, index) =>
      aVersion(index + 2, { parents: [{ id: 10, number: 1 }] }),
    );
    renderDetail({ at: "/models/1?tab=files", history: page([v1, ...branches], 10) });

    const history = await screen.findByRole("list", { name: "Design history" });
    const graph = history.parentElement?.querySelector("svg");
    expect(Number(graph?.getAttribute("width"))).toBeLessThanOrEqual(128);
    for (const row of within(history).getAllByRole("button")) {
      expect(parseFloat(row.style.paddingInlineStart)).toBeLessThanOrEqual(136);
    }
  });

  it("lines names up from v9 to v10", async () => {
    const versions = Array.from({ length: 10 }, (_, index) => aVersion(index + 1));
    renderDetail({ at: "/models/1?tab=files", history: page(versions, 100) });

    const history = await screen.findByRole("list", { name: "Design history" });
    const tags = within(history)
      .getAllByRole("button")
      .map((row) => {
        const tag = row.firstElementChild;
        if (!(tag instanceof HTMLElement)) throw new Error("version tag missing");
        return tag;
      });
    expect(tags.map((tag) => tag.textContent)).toContain("v9");
    expect(new Set(tags.map((tag) => tag.style.minWidth)).size).toBe(1);
    expect(tags[0].style.minWidth).toContain("3ch");
  });

  it("scrolls a long history within itself to the inspected version", async () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(420);
    const versions = Array.from({ length: 40 }, (_, index) => aVersion(index + 1));
    renderDetail({ at: "/models/1?tab=files&version=3", history: page(versions, 400) });

    const history = await screen.findByRole("list", { name: "Design history" });
    const region = history.closest<HTMLElement>("[data-history-scroll]");
    if (!region) throw new Error("history scroll region missing");
    expect(region.style.maxHeight).not.toBe("");
    const item = within(history).getByRole("button", { current: true }).closest("li")!;
    const height = parseFloat(item.style.height);
    const top = Array.from(history.children).indexOf(item) * height;
    await waitFor(() => expect(region.scrollTop).toBeGreaterThan(0));
    expect(region.scrollTop).toBeLessThanOrEqual(top);
    expect(region.scrollTop + 420).toBeGreaterThanOrEqual(top + height);
    expect(screen.getByRole("heading", { name: "v3" })).toBeInTheDocument();
  });

  it("says which version cards use while the overview shows another", async () => {
    renderDetail({ at: "/models/1?version=2" });

    expect(
      await screen.findByText("You are viewing v2. Cards and quick print use v1."),
    ).toBeVisible();
  });

  it("draws the history newest first", async () => {
    renderDetail({ at: "/models/1?tab=files" });

    const history = await screen.findByRole("list", { name: "Design history" });
    const rows = within(history).getAllByRole("button");
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining("Lens opening"),
      expect.stringContaining("Lightweight braces"),
      expect.stringContaining("Original design"),
    ]);
    expect(rows[0]).toHaveTextContent("From v2 · No G-code");
    expect(rows[2]).toHaveTextContent("Existing files");
    expect(rows[2]).toHaveTextContent("Active");
  });

  it("marks the newest version of each branch instead of every untested one", async () => {
    // v2 and v3 both branch from v1; v4 continues v2.
    const branched = [
      aVersion(1, { label: "Original design" }),
      aVersion(2, { gcode_count: 0, recommended_file_id: null }),
      aVersion(3, { parents: [{ id: 10, number: 1 }], gcode_count: 0, recommended_file_id: null }),
      aVersion(4, { parents: [{ id: 20, number: 2 }], gcode_count: 0, recommended_file_id: null }),
    ];
    renderDetail({ at: "/models/1?tab=files", history: page(branched, 10) });

    const history = await screen.findByRole("list", { name: "Design history" });
    const [v4row, v3row, v2row] = within(history).getAllByRole("button");
    expect(v4row).toHaveTextContent("Latest");
    expect(v3row).toHaveTextContent("Latest");
    expect(v2row).not.toHaveTextContent("Latest");
    expect(within(history).queryByText("Untested")).toBeNull();
  });

  it("removes a mistaken version after confirmation, then shows the active one", async () => {
    const user = userEvent.setup();
    const mistaken = aVersion(2, {
      label: "Wrong file",
      gcode_count: 0,
      recommended_file_id: null,
    });
    const { requestsWithMethod } = renderDetail({
      at: "/models/1?tab=files&version=2",
      history: page([v1, mistaken], 10),
      routes: { "DELETE /api/v1/models/1/design-versions/20": json(null, 204) },
    });

    await user.click(await screen.findByRole("button", { name: "Remove v2" }));
    const dialog = await screen.findByRole("dialog", { name: "Remove v2?" });
    expect(requestsWithMethod("DELETE")).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Remove v2" }));

    await waitFor(() =>
      expect(requestsWithMethod("DELETE").map(({ url }) => url)).toEqual([
        "/api/v1/models/1/design-versions/20",
      ]),
    );
    await waitFor(() =>
      expect(screen.getByLabelText("Location")).not.toHaveTextContent("version="),
    );
  });

  it("offers no removal for a version the history depends on", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files&version=2" });

    // v2 has G-code, prints and a later version based on it; v1 is active.
    await screen.findByRole("region", { name: "v2 · Lightweight braces" });
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: /Original design/ }));
    await screen.findByRole("region", { name: "v1 · Original design" });
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
  });

  it("explains a refused removal", async () => {
    const user = userEvent.setup();
    const mistaken = aVersion(2, { gcode_count: 0, recommended_file_id: null });
    renderDetail({
      at: "/models/1?tab=files&version=2",
      history: page([v1, mistaken], 10),
      routes: {
        "DELETE /api/v1/models/1/design-versions/20": json(
          { detail: "design_version_shared" },
          409,
        ),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Remove v2" }));
    const dialog = await screen.findByRole("dialog", { name: "Remove v2?" });
    await user.click(within(dialog).getByRole("button", { name: "Remove v2" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "A share link shows v2. Delete that link first.",
    );
  });

  it("asks once more before deleting from storage that wants a confirmation", async () => {
    const user = userEvent.setup();
    const mistaken = aVersion(2, { gcode_count: 0, recommended_file_id: null });
    const { requestsWithMethod, route } = renderDetail({
      at: "/models/1?tab=files&version=2",
      history: page([v1, mistaken], 10),
      routes: {
        "DELETE /api/v1/models/1/design-versions/20": json(
          { detail: "storage_risk_confirmation_required" },
          409,
        ),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Remove v2" }));
    const dialog = await screen.findByRole("dialog", { name: "Remove v2?" });
    await user.click(within(dialog).getByRole("button", { name: "Remove v2" }));
    await within(dialog).findByRole("alert");
    route({ "DELETE /api/v1/models/1/design-versions/20": json(null, 204) });
    await user.click(within(dialog).getByRole("button", { name: "Remove anyway" }));

    await waitFor(() =>
      expect(requestsWithMethod("DELETE").map(({ url }) => url)).toEqual([
        "/api/v1/models/1/design-versions/20",
        "/api/v1/models/1/design-versions/20?confirm_storage_risk=true",
      ]),
    );
  });

  it("suggests activating a newer version that printed well", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1" });

    const suggestion = await screen.findByRole("note", { name: "Activation suggestion" });
    expect(suggestion).toHaveTextContent(
      "v2 · Lightweight braces is newer than the active v1 and has printed successfully.",
    );
    await user.click(within(suggestion).getByRole("button", { name: "Activate v2" }));

    expect(await screen.findByRole("dialog", { name: "Activate v2?" })).toBeVisible();
  });

  it("suggests nothing while a newer version has not printed well", async () => {
    const shaky = aVersion(2, { prints: { completed: 1, failed: 3, last_printed_at: null } });
    renderDetail({ at: "/models/1", history: page([v1, shaky], 10) });

    await screen.findByRole("combobox", { name: "Design version" });
    expect(screen.queryByRole("note", { name: "Activation suggestion" })).toBeNull();
  });

  it("keeps a dismissed suggestion away", async () => {
    const user = userEvent.setup();
    const first = renderDetail({ at: "/models/1" });

    const suggestion = await screen.findByRole("note", { name: "Activation suggestion" });
    await user.click(within(suggestion).getByRole("button", { name: "Keep v1" }));
    expect(screen.queryByRole("note", { name: "Activation suggestion" })).toBeNull();
    first.unmount();

    renderDetail({ at: "/models/1" });
    await screen.findByRole("combobox", { name: "Design version" });
    expect(screen.queryByRole("note", { name: "Activation suggestion" })).toBeNull();
  });

  it("reports a version's outcomes with estimates labelled as such", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files" });

    await user.click(await screen.findByRole("button", { name: /Lightweight braces/ }));

    const summary = await screen.findByRole("region", { name: "v2 · Lightweight braces" });
    expect(within(summary).getByText("Prints").nextSibling).toHaveTextContent(
      "3 of 4 succeeded · 75%",
    );
    expect(within(summary).getByText("Slicer estimate").nextSibling).toHaveTextContent("46 g");
    await waitFor(() => expect(screen.getByLabelText("Location")).toHaveTextContent("version=2"));
  });

  it("says why a version has nothing to report rather than showing zero", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files" });

    await user.click(await screen.findByRole("button", { name: /Lens opening/ }));

    const summary = await screen.findByRole("region", { name: "v3 · Lens opening" });
    expect(within(summary).getByText("Prints").nextSibling).toHaveTextContent("Not printed yet");
    expect(within(summary).getByText("Slicer estimate").nextSibling).toHaveTextContent(
      "No G-code yet",
    );
    // Nothing to view, so no disabled button stands in for it.
    expect(within(summary).queryByRole("button", { name: "View G-code" })).toBeNull();
  });

  it("activates only after confirmation, from the active version it saw", async () => {
    const user = userEvent.setup();
    const { requestsWithMethod } = renderDetail({
      at: "/models/1?tab=files&version=2",
      routes: { "POST /api/v1/models/1/design-versions/20/activate": json(page([v1, v2, v3], 20)) },
    });

    await user.click(await screen.findByRole("button", { name: "Activate v2" }));
    const dialog = await screen.findByRole("dialog", { name: "Activate v2?" });
    const activations = () =>
      requestsWithMethod("POST")
        .filter((request) => request.url.includes("/design-versions/"))
        .map(({ url, body }) => ({ url, body }));
    expect(activations()).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Activate v2" }));

    await waitFor(() =>
      expect(activations()).toEqual([
        {
          url: "/api/v1/models/1/design-versions/20/activate",
          body: JSON.stringify({ expected_active_version_id: 10 }),
        },
      ]),
    );
  });

  it("warns that a version without G-code cannot be quick printed once active", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files&version=3" });

    await user.click(await screen.findByRole("button", { name: "Activate v3" }));

    const dialog = await screen.findByRole("dialog", { name: "Activate v3?" });
    expect(within(dialog).getByRole("note")).toHaveTextContent(
      "v3 has no G-code yet. Quick print stays unavailable until you add a Revision to it",
    );
  });

  it("explains a refused activation when another one won", async () => {
    const user = userEvent.setup();
    renderDetail({
      at: "/models/1?tab=files&version=2",
      routes: {
        "POST /api/v1/models/1/design-versions/20/activate": json(
          { detail: "design_version_active_changed" },
          409,
        ),
      },
    });

    await user.click(await screen.findByRole("button", { name: "Activate v2" }));
    const dialog = await screen.findByRole("dialog", { name: "Activate v2?" });
    await user.click(within(dialog).getByRole("button", { name: "Activate v2" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Someone else changed the active version.",
    );
  });

  it("compares two versions side by side with independent selectors", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files&version=2" });

    await user.click(await screen.findByRole("button", { name: "Compare" }));

    const compare = await screen.findByRole("region", { name: "Compare versions" });
    const reference = within(compare).getByRole("combobox", { name: "Reference" });
    const other = within(compare).getByRole("combobox", { name: "Compare" });
    expect(reference).toHaveDisplayValue("v1 · Original design");
    expect(other).toHaveDisplayValue("v2 · Lightweight braces");
    const estimates = within(compare).getByRole("row", { name: /^Slicer estimate/ });
    expect(
      within(estimates)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    ).toEqual(["Not recorded in its G-code", "46 g"]);

    await user.selectOptions(reference, "30");
    expect(reference).toHaveDisplayValue("v3 · Lens opening");
    expect(other).toHaveDisplayValue("v2 · Lightweight braces");

    await user.click(within(compare).getByRole("button", { name: "Swap versions" }));
    expect(reference).toHaveDisplayValue("v2 · Lightweight braces");
    expect(other).toHaveDisplayValue("v3 · Lens opening");
  });

  it("compares the active first version against the newest from the older side", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files" });

    await user.click(await screen.findByRole("button", { name: "Compare with v3" }));

    const compare = await screen.findByRole("region", { name: "Compare versions" });
    expect(within(compare).getByRole("combobox", { name: "Reference" })).toHaveDisplayValue(
      "v1 · Original design",
    );
    expect(within(compare).getByRole("combobox", { name: "Compare" })).toHaveDisplayValue(
      "v3 · Lens opening",
    );
    expect(within(compare).getByRole("heading", { name: "Compare versions" })).toHaveFocus();
  });

  it("goes back to the Model from Compare", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files&version=2" });

    await user.click(await screen.findByRole("button", { name: "Compare" }));
    const compare = await screen.findByRole("region", { name: "Compare versions" });
    await user.click(within(compare).getByRole("button", { name: /^Back to / }));

    expect(screen.queryByRole("region", { name: "Compare versions" })).toBeNull();
    expect(screen.getByRole("region", { name: "v2 · Lightweight braces" })).toBeVisible();
  });

  it("switches Compare to the geometry of both versions in one scene", async () => {
    const user = userEvent.setup();
    renderDetail({ at: "/models/1?tab=files&version=2" });

    await user.click(await screen.findByRole("button", { name: "Compare" }));
    const compare = await screen.findByRole("region", { name: "Compare versions" });
    const views = within(compare).getByRole("tablist", { name: "Compare view" });
    expect(within(views).getByRole("tab", { name: "Side by side" })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    await user.click(within(views).getByRole("tab", { name: "Geometry changes" }));
    expect(await within(compare).findByRole("region", { name: "Geometry changes" })).toBeVisible();
    // The facts table stays for both versions, without its own viewers.
    expect(within(compare).getByRole("row", { name: /^Prints/ })).toBeVisible();
    expect(within(compare).queryByRole("row", { name: /^3D preview/ })).toBeNull();

    await user.click(within(views).getByRole("tab", { name: "Side by side" }));
    expect(within(compare).queryByRole("region", { name: "Geometry changes" })).toBeNull();
  });

  it("files a new G-code Revision under the inspected version", async () => {
    const user = userEvent.setup();
    let sent: FormData | null = null;
    renderDetail({
      at: "/models/1?tab=revisions&version=2",
      routes: {
        "POST /api/v1/models/1/gcode-revisions": (_url, init) => {
          if (init?.body instanceof FormData) sent = init.body;
          return json(detailModel);
        },
      },
    });

    await user.click((await screen.findAllByRole("button", { name: /Add revision/ }))[0]);
    const dialog = await screen.findByRole("dialog", { name: "Add G-code revision" });
    expect(within(dialog).getByText("v2 · Lightweight braces")).toBeVisible();
    const input = dialog.querySelector<HTMLInputElement>("input[type=file]");
    if (!input) throw new Error("file input missing");
    await user.upload(input, new File(["G28\n"], "braces.gcode", { type: "text/plain" }));
    await user.click(within(dialog).getByRole("button", { name: "Add revision" }));

    await waitFor(() => expect(sent?.get("design_version_id")).toBe("20"));
  });
});

describe("NewVersionDialog", () => {
  function renderDialog(routes: RenderAppOptions["routes"] = {}) {
    const onCreated = vi.fn<() => Promise<void>>(async () => {});
    const onOpenVersion = vi.fn<(number: number) => void>();
    const result = renderApp(
      <NewVersionDialog
        modelId={1}
        versions={page([v1, v2, v3], 10).items}
        basedOn={v2}
        active={v1}
        onClose={vi.fn<() => void>()}
        onCreated={onCreated}
        onOpenVersion={onOpenVersion}
      />,
      { routes },
    );
    return { ...result, onCreated, onOpenVersion };
  }

  async function choose(user: ReturnType<typeof userEvent.setup>, file: File) {
    const input = document.querySelector<HTMLInputElement>("input[type=file]");
    if (!input) throw new Error("file input missing");
    await user.upload(input, file);
  }

  it("bases a new version on the inspected one", async () => {
    renderDialog();

    expect(await screen.findByRole("combobox", { name: "Based on" })).toHaveDisplayValue(
      "v2 · Lightweight braces",
    );
    expect(
      screen.getByText(
        "Create a new version from v2. Your active version stays on v1 until you choose to switch.",
      ),
    ).toBeVisible();
  });

  it("stops a duplicate upload, naming the version that holds it", async () => {
    const user = userEvent.setup();
    const { onOpenVersion, requestsWithMethod } = renderDialog({
      "POST /api/v1/models/1/design-versions/preflight": json({
        status: "duplicate",
        design_version_id: 20,
        design_version_number: 2,
      }),
    });

    await choose(user, new File(["solid a"], "mount.stl"));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This file is already v2 of this Model.",
    );
    expect(screen.getByRole("button", { name: "Create version" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Open v2" }));
    expect(onOpenVersion).toHaveBeenCalledWith(2);
    expect(requestsWithMethod("POST").map((request) => request.url)).toEqual([
      "/api/v1/models/1/design-versions/preflight",
    ]);
  });

  it("refuses G-code, which joins a version as a Revision instead", async () => {
    const user = userEvent.setup({ applyAccept: false });
    renderDialog();

    await choose(user, new File(["G28"], "mount.gcode"));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Choose a geometry file such as STL, 3MF, OBJ or STEP.",
    );
  });

  it("uploads geometry with every field the dialog collects", async () => {
    const user = userEvent.setup();
    const { requestsWithMethod, onCreated } = renderDialog({
      "POST /api/v1/models/1/design-versions/preflight": json({ status: "available" }),
      "POST /api/v1/artifact-uploads": json({
        id: "up-1",
        state: "completed",
        job_id: null,
      }),
      "GET /api/v1/artifact-uploads/up-1/plan": json({
        session_id: "up-1",
        mode: "api_chunks",
        chunk_size: 1024,
        max_parallel: 1,
        upload_path: "",
        uploaded_parts: [{ index: 0, offset: 0, size_bytes: 7, sha256: "x" }],
        expires_at: "2026-12-31T00:00:00Z",
      }),
      "POST /api/v1/artifact-uploads/up-1/finalize": json({
        id: "up-1",
        state: "completed",
        job_id: null,
      }),
    });

    await choose(user, new File(["solid b"], "offset.stl"));
    await screen.findByRole("button", { name: "Create version" });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Create version" })).toBeEnabled(),
    );
    await user.selectOptions(screen.getByRole("combobox", { name: /Also based on/ }), "10");
    await user.type(screen.getByRole("textbox", { name: /Version name/ }), "Offset mount");
    await user.type(screen.getByRole("textbox", { name: /What changed/ }), "Moved the slots.");
    await user.click(screen.getByRole("button", { name: "Create version" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    const created = requestsWithMethod("POST").find((request) =>
      request.url.endsWith("/artifact-uploads"),
    );
    expect(JSON.parse(created?.body ?? "{}")).toMatchObject({
      purpose: "design_version",
      target_role: "model_design_version",
      target_id: "1",
      parent_version_ids: [20, 10],
      version_label: "Offset mount",
      version_notes: "Moved the slots.",
      filename: "offset.stl",
    });
  });
});
