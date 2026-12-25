/**
 * The Filters picker leads with in-place quick filters, groups the remaining
 * categories, summarizes what each is set to and clears one category alone.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { LibraryFilterPicker } from "@/components/library-filter-picker";
import { filterResults } from "@/components/library-filter-results-loader";
import type { LibraryFilterField } from "@/components/library-filter-categories";
import { readLibraryFilters } from "@/features/library/filters";
import { readLibraryLocation } from "@/features/library/url";
import { aModelFacets, aTag } from "@/test-support/factories";
import { renderApp } from "@/test-support/render";

const onChange = vi.fn<(key: LibraryFilterField, values: string[]) => void>();
type PickerProps = Parameters<typeof LibraryFilterPicker>[0];

function renderPicker(query = "", overrides: Partial<PickerProps> = {}) {
  const params = new URLSearchParams(query);
  const { filters } = readLibraryFilters(params, readLibraryLocation(params), true);
  onChange.mockReset();
  const onRetry = vi.fn<() => void>();
  renderApp(
    <LibraryFilterPicker
      filters={filters}
      facets={aModelFacets({
        material_type: [
          { value: "PLA", count: 2 },
          { value: "PETG", count: 1 },
        ],
        printed: [
          { value: "yes", count: 1 },
          { value: "no", count: 2 },
        ],
      })}
      tags={[]}
      printers={[]}
      canViewPrinters={false}
      activeCount={0}
      loading={false}
      error={false}
      onRetry={onRetry}
      onChange={onChange}
      onReset={vi.fn<() => void>()}
      onClose={vi.fn<() => void>()}
      {...overrides}
    />,
  );
  return { onRetry };
}

function manyTags(count: number) {
  return Array.from({ length: count }, (_, index) =>
    aTag({ id: index + 1, name: `Tag ${index}`, slug: `tag-${index}`, model_count: count - index }),
  );
}

const drawnChoices = () => document.querySelectorAll('[role="checkbox"]').length;

function giveResultsHeight() {
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(500);
}

beforeAll(() => filterResults.load());
afterEach(() => vi.restoreAllMocks());

describe("LibraryFilterPicker", () => {
  it.each([
    { section: "Quick filters", member: "Favorites" },
    { section: "Files and library", member: "File type" },
    { section: "Printing", member: "Material" },
  ])("lists $member under $section", ({ section, member }) => {
    renderPicker();
    const region = screen.getByRole("region", { name: section });
    expect(within(region).getByText(member)).toBeVisible();
  });

  it("toggles Favorites without leaving the category list", async () => {
    renderPicker();
    await userEvent.click(screen.getByRole("switch", { name: "Favorites" }));
    expect(onChange).toHaveBeenCalledWith("favorites", ["true"]);
    expect(screen.getByRole("region", { name: "Printing" })).toBeVisible();
  });

  it("chooses a two-state value in place", async () => {
    renderPicker();
    const printed = screen.getByRole("group", { name: "Printed" });
    await userEvent.click(within(printed).getByRole("button", { name: "Not printed" }));
    expect(onChange).toHaveBeenCalledWith("printed", ["no"]);
  });

  it("keeps quick choices available during a catalog read", async () => {
    renderPicker("", { facets: undefined, loading: true });

    expect(screen.getByRole("status")).toHaveTextContent("Loading filter values…");
    const similar = screen.getByRole("group", { name: "Has similar candidates" });
    await userEvent.click(within(similar).getByRole("button", { name: "Yes" }));

    expect(onChange).toHaveBeenCalledWith("has_similar_candidates", ["yes"]);
  });

  it("allows retrying a failed catalog read while keeping the quick filters", async () => {
    const { onRetry } = renderPicker("favorites=true", { facets: undefined, error: true });

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Filter values could not be loaded.");
    expect(screen.getByRole("switch", { name: "Favorites" })).toBeChecked();
    await userEvent.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(onRetry).toHaveBeenCalledOnce();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("marks Any as chosen until a two-state value applies", () => {
    renderPicker("printed=yes");
    const printed = screen.getByRole("group", { name: "Printed" });
    expect(within(printed).getByRole("button", { name: "Printed" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(within(printed).getByRole("button", { name: "Any" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("clears a two-state filter through Any", async () => {
    renderPicker("has_similar_candidates=yes");
    const similar = screen.getByRole("group", { name: "Has similar candidates" });
    await userEvent.click(within(similar).getByRole("button", { name: "Any" }));
    expect(onChange).toHaveBeenCalledWith("has_similar_candidates", []);
  });

  it("summarizes the values a category is set to", () => {
    renderPicker("material_type=PLA&material_type=PETG");
    expect(screen.getByRole("button", { name: "Material: PLA, PETG" })).toBeVisible();
  });

  it("summarizes an uploaded date range", () => {
    renderPicker("uploaded_after=2026-01-01&uploaded_before=2026-02-01");
    expect(screen.getByRole("button", { name: "Uploaded: 2026-01-01 – 2026-02-01" })).toBeVisible();
  });

  it("clears only the open category", async () => {
    renderPicker("material_type=PLA&file_type=stl");
    await userEvent.click(screen.getByRole("button", { name: /^Material/ }));
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(onChange.mock.calls).toEqual([["material_type", []]]);
  });

  it("clears both ends of an uploaded range", async () => {
    renderPicker("uploaded_after=2026-01-01&uploaded_before=2026-02-01");
    await userEvent.click(screen.getByRole("button", { name: /^Uploaded/ }));
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(onChange.mock.calls).toEqual([
      ["uploaded_after", []],
      ["uploaded_before", []],
    ]);
  });

  it("offers no Clear for a category without a selection", async () => {
    renderPicker();
    await userEvent.click(screen.getByRole("button", { name: /^Material/ }));
    expect(screen.queryByRole("button", { name: "Clear" })).not.toBeInTheDocument();
  });

  it("draws a bounded number of choices for thousands of tags", async () => {
    giveResultsHeight();
    renderPicker("", { tags: manyTags(3000) });

    await userEvent.click(screen.getByRole("button", { name: "Tags" }));

    expect(screen.getByLabelText("Tag 5")).toBeVisible();
    expect(drawnChoices()).toBeLessThanOrEqual(50);
  });

  it("draws a bounded number of choices for a search across categories", async () => {
    giveResultsHeight();
    renderPicker("", { tags: manyTags(3000) });

    await userEvent.type(screen.getByRole("searchbox"), "t");

    expect(screen.getByLabelText("PETG")).toBeVisible();
    expect(screen.getByLabelText("Tag 5")).toBeVisible();
    expect(drawnChoices()).toBeLessThanOrEqual(100);
  });

  it("starts a category at its top", async () => {
    renderPicker("", { tags: manyTags(20) });
    const scroller = screen.getByRole("region", { name: "Quick filters" }).parentElement!;
    scroller.scrollTop = 300;
    await userEvent.setup().click(screen.getByRole("button", { name: "Tags" }));
    expect(screen.getByRole("checkbox", { name: "Tag 0" })).toBeVisible();
    expect(scroller.scrollTop).toBe(0);
  });

  it("finds a tag far down the list by typing", async () => {
    giveResultsHeight();
    renderPicker("", { tags: manyTags(3000) });
    await userEvent.click(screen.getByRole("button", { name: "Tags" }));

    await userEvent.type(screen.getByRole("searchbox"), "tag 2718");
    await userEvent.click(screen.getByRole("checkbox", { name: "Tag 2718" }));

    expect(onChange.mock.calls).toEqual([["tag", ["tag-2718"]]]);
  });

  it("removes a ticked tag that the catalog no longer lists", async () => {
    giveResultsHeight();
    renderPicker("tag=retired", { tags: manyTags(3000) });
    await userEvent.click(screen.getByRole("button", { name: "Tags: retired" }));

    await userEvent.click(screen.getByRole("checkbox", { name: "retired", checked: true }));

    expect(onChange.mock.calls).toEqual([["tag", []]]);
  });

  it("lists every value of a short category", async () => {
    renderPicker("material_type=PETG");

    await userEvent.click(screen.getByRole("button", { name: "Material: PETG" }));

    expect(screen.getAllByRole("listitem").map((row) => row.textContent)).toEqual([
      "PLA2",
      "PETG1",
    ]);
    expect(screen.getByRole("checkbox", { name: "PETG" })).toBeChecked();
  });
});
