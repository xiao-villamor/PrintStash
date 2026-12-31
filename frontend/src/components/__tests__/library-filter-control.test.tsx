/**
 * The Filters button works before the picker's results are loaded: it opens a
 * focused, usable panel at once, asks for the code early and reports a failure.
 */
import { act, fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LibraryFilterControl } from "@/components/library-filter-control";
import { filterResults } from "@/components/library-filter-results-loader";
import { readLibraryFilters } from "@/features/library/filters";
import { readLibraryLocation } from "@/features/library/url";
import { aModelFacets, aTag } from "@/test-support/factories";
import { renderApp } from "@/test-support/render";

type Results = Awaited<ReturnType<typeof filterResults.load>>;
const results = () => import("@/components/library-filter-results");
const load = vi.spyOn(filterResults, "load");

const button = () => screen.getByRole("button", { name: "Filters" });
const search = () => screen.getByRole("searchbox");
const onReset = vi.fn<() => void>();

function renderControl(query = "", activeCount = 0, narrow = false) {
  const params = new URLSearchParams(query);
  const { filters } = readLibraryFilters(params, readLibraryLocation(params), true);
  return renderApp(
    <LibraryFilterControl
      className=""
      activeCount={activeCount}
      onOpen={vi.fn<() => void>()}
      filters={filters}
      facets={aModelFacets({})}
      tags={[aTag({ id: 1, name: "Bracket", slug: "bracket" })]}
      printers={[]}
      canViewPrinters={false}
      onReadyChange={vi.fn<() => void>()}
      loading={false}
      error={false}
      onRetry={vi.fn<() => void>()}
      onChange={vi.fn<() => void>()}
      onReset={onReset}
    />,
    { matchesMedia: (media) => narrow && media.includes("max-width") },
  );
}

beforeEach(() => {
  onReset.mockReset();
  load.mockReset().mockImplementation(results);
});

describe("LibraryFilterControl", () => {
  it("finds Ready to print among the quick filters by name", async () => {
    load.mockResolvedValue(await results());
    renderControl();
    const user = userEvent.setup();
    await user.click(button());
    await user.type(search(), "ready to print");
    expect(await screen.findByRole("switch", { name: "Ready to print" })).not.toBeChecked();
    expect(screen.queryByText("No matching filters or values.")).toBeNull();
    await user.clear(search());
    await user.type(search(), "material");
    expect(screen.queryByRole("switch", { name: "Ready to print" })).toBeNull();
  });

  it("does not load the results with the Library", () => {
    renderControl("material_type=PLA", 1);
    expect(button()).toHaveTextContent("1");
    expect(load).not.toHaveBeenCalled();
  });

  it.each([
    { intent: "pointing to it", act: () => fireEvent.pointerEnter(button()) },
    { intent: "focusing it", act: () => fireEvent.focus(button()) },
  ])("loads the results on $intent", ({ act: intend }) => {
    renderControl();
    intend();
    expect(load).toHaveBeenCalledTimes(1);
  });

  it.each([
    { how: "the mouse", keyboard: false, narrow: false },
    { how: "the keyboard", keyboard: true, narrow: false },
    { how: "the mouse in a narrow window", keyboard: false, narrow: true },
    { how: "the keyboard in a narrow window", keyboard: true, narrow: true },
  ])("opens with $how while the results load", async ({ keyboard, narrow }) => {
    load.mockReturnValue(new Promise(() => {}));
    renderControl("", 0, narrow);
    const user = userEvent.setup();
    if (keyboard) await user.tab().then(() => user.keyboard("{Enter}"));
    else await user.click(button());
    expect(button()).toHaveAttribute("aria-expanded", "true");
    expect(search()).toHaveFocus();
    expect(document.querySelector('[aria-busy="true"]')).not.toBeNull();
  });

  it("keeps the typed search when the results arrive", async () => {
    const arrival = Promise.withResolvers<Results>();
    load.mockReturnValue(arrival.promise);
    renderControl();
    const user = userEvent.setup();
    await user.click(button());
    await user.type(search(), "brac");
    const typedInto = search();
    const module = await results();
    await act(async () => arrival.resolve(module));
    expect(screen.getByRole("checkbox", { name: "Bracket" })).toBeVisible();
    expect(search()).toBe(typedInto);
    expect(typedInto).toHaveFocus();
    expect(typedInto).toHaveValue("brac");
  });

  it("resets the filters while the results load", async () => {
    load.mockReturnValue(new Promise(() => {}));
    renderControl("material_type=PLA", 1);
    const user = userEvent.setup();
    await user.click(button());
    await user.click(screen.getByRole("button", { name: "Reset filters" }));
    expect(onReset).toHaveBeenCalledTimes(1);
  });

  it("reports results that failed to load", async () => {
    load.mockRejectedValue(new Error("missing chunk"));
    renderControl();
    await userEvent.setup().click(button());
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
    expect(screen.getByRole("button", { name: "Reload page" })).toBeVisible();
    expect(search()).toHaveFocus();
  });

  it("asks again when opened after a failure", async () => {
    load.mockRejectedValue(new Error("missing chunk"));
    renderControl();
    const user = userEvent.setup();
    await user.click(button());
    await screen.findByRole("alert");
    await user.keyboard("{Escape}");
    expect(button()).toHaveFocus();
    load.mockImplementation(results);
    await user.click(button());
    expect(await screen.findByRole("button", { name: "Tags" })).toBeVisible();
  });
});
