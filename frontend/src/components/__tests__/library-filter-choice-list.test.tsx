/**
 * A filter with thousands of values draws only the rows near the reader. Every
 * value keeps its order, count, position in the list and place in the tab order.
 */
import { act, fireEvent, screen, within } from "@testing-library/react";
import { useRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  LibraryFilterChoiceList,
  type FilterChoice,
} from "@/components/library-filter-choice-list";
import { renderApp } from "@/test-support/render";

const VIEWPORT = 500;
const ROW = 25;
const onSelect = vi.fn<(value: string, checked: boolean) => void>();

function someChoices(count: number, checked: string[] = []): FilterChoice[] {
  return Array.from({ length: count }, (_, index) => ({
    value: `tag-${index}`,
    label: `Tag ${index}`,
    count: count - index,
    checked: checked.includes(`tag-${index}`),
    select: (next) => onSelect(`tag-${index}`, next),
  }));
}

function Results({ initial }: { initial: FilterChoice[] }) {
  const scroll = useRef<HTMLDivElement>(null);
  const [choices, setChoices] = useState<FilterChoice[]>([]);
  return (
    <>
      <button type="button" onClick={() => setChoices(initial)}>
        Show all
      </button>
      <button type="button" onClick={() => setChoices(initial.slice(0, 20))}>
        Show few
      </button>
      <div ref={scroll} data-testid="results">
        {choices.length > 0 && <LibraryFilterChoiceList choices={choices} scrollRef={scroll} />}
      </div>
    </>
  );
}

function renderChoices(count: number, checked?: string[]) {
  renderApp(<Results initial={someChoices(count, checked)} />);
  fireEvent.click(screen.getByRole("button", { name: "Show all" }));
}

function scrollToRow(index: number) {
  const results = screen.getByTestId("results");
  results.scrollTop = index * ROW;
  fireEvent.scroll(results);
}

const drawn = () =>
  screen.getAllByRole("listitem").map((row) => Number(row.getAttribute("aria-posinset")) - 1);

beforeEach(() => {
  onSelect.mockReset();
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(VIEWPORT);
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(5000 * ROW);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    function (this: HTMLElement) {
      const scrolled = this.role === "list" ? (this.parentElement?.scrollTop ?? 0) : 0;
      return new DOMRect(0, -scrolled, 340, this.role === "listitem" ? ROW : VIEWPORT);
    },
  );
});

afterEach(() => vi.restoreAllMocks());

describe("LibraryFilterChoiceList", () => {
  it("keeps values in order with their counts", () => {
    renderChoices(5000);
    scrollToRow(2500);

    const rows = screen.getAllByRole("listitem");

    expect(rows.map((row) => row.textContent)).toEqual(
      drawn().map((index) => `Tag ${index}${5000 - index}`),
    );
    expect(drawn()).toEqual(drawn().toSorted((a, b) => a - b));
    expect(drawn()).toContain(2500);
  });

  it("reports each value's position in the whole list", () => {
    renderChoices(5000);
    scrollToRow(2500);

    const row = screen.getByRole("checkbox", { name: "Tag 2510" }).closest('[role="listitem"]');

    expect(row).toHaveAttribute("aria-setsize", "5000");
    expect(row).toHaveAttribute("aria-posinset", "2511");
  });

  it("gives the scrollbar the height of every row", () => {
    renderChoices(5000);

    expect(screen.getByRole("list")).toHaveStyle({ height: `${5000 * ROW}px` });
  });

  it("clears a ticked value reached by scrolling", () => {
    renderChoices(5000, ["tag-3000"]);
    scrollToRow(2995);
    const ticked = screen.getByRole("checkbox", { name: "Tag 3000" });
    expect(ticked).toBeChecked();

    fireEvent.click(ticked);

    expect(onSelect.mock.calls).toEqual([["tag-3000", false]]);
  });

  it.each([{ count: 101 }, { count: 1000 }, { count: 5000 }])(
    "bounds the rows it draws for $count values",
    ({ count }) => {
      renderChoices(count);
      scrollToRow(count / 2);

      expect(screen.getAllByRole("checkbox").length).toBeLessThanOrEqual(50);
    },
  );

  it.each([{ count: 1 }, { count: 100 }])("draws all of $count values", ({ count }) => {
    renderChoices(count);

    expect(screen.getAllByRole("checkbox")).toHaveLength(count);
  });

  it("keeps the ends of the list in the tab order", () => {
    renderChoices(5000);
    scrollToRow(2500);

    expect([drawn()[0], drawn().at(-1)]).toEqual([0, 4999]);
  });

  it("keeps the focused value with its neighbours after scrolling away", () => {
    renderChoices(5000);
    scrollToRow(1000);
    const focused = screen.getByRole("checkbox", { name: "Tag 1005" });
    act(() => focused.focus());

    scrollToRow(4000);

    expect(focused).toHaveFocus();
    expect(drawn()).toEqual(expect.arrayContaining([1004, 1005, 1006, 4000]));
  });

  it("keeps focus when a shorter result draws every row", () => {
    renderChoices(5000);
    const focused = screen.getByRole("checkbox", { name: "Tag 3" });
    act(() => focused.focus());

    fireEvent.click(screen.getByRole("button", { name: "Show few" }));

    expect(within(screen.getByRole("list")).getAllByRole("checkbox")).toHaveLength(20);
    expect(focused).toHaveFocus();
  });
});
