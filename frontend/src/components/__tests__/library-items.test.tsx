/** Library grid resizing, card identity, and right-inspector motion. */
import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { useMemo, useRef, useState } from "react";
import { LibraryItems } from "@/components/library-items";
import { NATIVE_RENDER_LIMIT } from "@/components/library-items-rendering";
import { PANE_SETTLED_EVENT } from "@/components/use-collections-pane-motion";
import { InspectorWillMoveEvent } from "@/components/use-inspector-motion";
import type { LibraryReadingRenderer } from "@/features/library/reading-position";
import { LibraryStartupContext, type LibraryStartup } from "@/lib/library-startup-context";

let width = 1000;
const ITEMS = Array.from({ length: 6 }, (_, index) => index);

function Grid({
  count = 6,
  virtualize = false,
  keepCollectionCardWidth = false,
  singleRow = false,
  layout = "grid",
  expectedCount,
  onRenderItem,
}: {
  onRenderItem?: (item: number) => void;
  count?: number;
  expectedCount?: number;
  virtualize?: boolean;
  keepCollectionCardWidth?: boolean;
  singleRow?: boolean;
  layout?: "grid" | "list";
}) {
  // The scroller is known before the grid mounts, as in the Library.
  const [node, setNode] = useState<HTMLDivElement | null>(null);
  const scroll = useMemo(() => ({ current: node }), [node]);
  const renderers = useRef(new Map<string, LibraryReadingRenderer>());
  return (
    <div ref={setNode}>
      {node && (
        <LibraryItems
          items={count === 6 ? ITEMS : Array.from({ length: count }, (_, index) => index)}
          itemKey={(item) => `item:${item}`}
          renderItem={(item) => {
            onRenderItem?.(item);
            return (
              <a href={`#${item}`} data-library-entry={`item:${item}`}>
                Card {item}
              </a>
            );
          }}
          scrollRef={scroll}
          readingRenderers={renderers}
          readingId="test"
          layout={layout}
          virtualize={virtualize}
          expectedCount={expectedCount}
          keepCollectionCardWidth={keepCollectionCardWidth}
          singleRow={singleRow}
        />
      )}
    </div>
  );
}

/** Card flights by key; jsdom has no Web Animations. */
const flights = new Map<string, Keyframe[]>();
const animate = HTMLElement.prototype.animate;

const grid = () => document.querySelector<HTMLElement>(".library-virtual-row")!;

function mockVirtualRows(rowHeight = () => 320) {
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(900);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    function (this: HTMLElement) {
      return this.hasAttribute("data-index")
        ? new DOMRect(0, 0, width, rowHeight())
        : new DOMRect();
    },
  );
}

function enableCardMotion() {
  const matchMedia = window.matchMedia;
  vi.spyOn(window, "matchMedia").mockImplementation((query) => ({
    ...matchMedia(query),
    matches: false,
  }));
  const root = grid().parentElement!;
  root.style.setProperty("--duration-fast", "200ms");
  root.style.setProperty("--ease-dock", "ease-out");
  return root.parentElement!;
}

beforeEach(() => {
  width = 1000;
  HTMLElement.prototype.animate = function (this: HTMLElement, keyframes) {
    if (Array.isArray(keyframes)) flights.set(this.dataset.libraryKey!, keyframes);
    // SAFETY: the grid only calls cancel() on its flights.
    return { cancel() {} } as Animation;
  };
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => width);
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});
afterEach(() => {
  cleanup();
  HTMLElement.prototype.animate = animate;
  flights.clear();
  delete document.documentElement.dataset.paneMoving;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("LibraryItems", () => {
  it("moves to the same column on the next virtualized row", () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
    render(<Grid count={144} virtualize />);
    const first = screen.getByRole("link", { name: "Card 0" });
    act(() => first.focus());
    fireEvent.keyDown(first, { key: "ArrowDown" });

    expect(screen.getByRole("link", { name: "Card 3" })).toHaveFocus();
  });

  it("moves vertically through Library list results", () => {
    render(<Grid layout="list" />);
    const first = screen.getByRole("link", { name: "Card 0" });
    act(() => first.focus());
    fireEvent.keyDown(first, { key: "ArrowRight" });
    expect(first).toHaveFocus();

    fireEvent.keyDown(first, { key: "ArrowDown" });
    expect(screen.getByRole("link", { name: "Card 1" })).toHaveFocus();
  });

  it("windows a folder once it holds more than four pages of cards", () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
    const view = render(<Grid count={60} virtualize />);
    expect(document.querySelector("[data-library-renderer=virtual]")).toBeNull();
    view.rerender(<Grid count={61} virtualize />);
    expect(document.querySelector("[data-library-renderer=virtual]")).not.toBeNull();
  });

  it("starts windowed when the whole result will outgrow native rendering", () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
    const view = render(<Grid count={24} expectedCount={200} virtualize />);
    expect(document.querySelector("[data-library-renderer=virtual]")).not.toBeNull();
    const card = screen.getByText("Card 0").closest("[data-library-key]");

    // Later pages cross the native limit without rebuilding the mounted cards.
    view.rerender(<Grid count={NATIVE_RENDER_LIMIT + 24} expectedCount={200} virtualize />);

    expect(screen.getByText("Card 0").closest("[data-library-key]")).toBe(card);
  });

  it("builds only the cards it renders from a long result", () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
    const built = new Set<number>();
    render(<Grid count={2000} virtualize onRenderItem={(item) => built.add(item)} />);
    const rendered = document.querySelectorAll("[data-library-key]").length;
    expect(rendered).toBeGreaterThan(0);
    expect(rendered).toBeLessThan(2000);
    expect(built.size).toBe(rendered);
  });

  it("waits for the opened view to show before rendering rows ahead", () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
    const startup = (complete: boolean): LibraryStartup => ({
      complete,
      canLoad: () => complete,
      request: () => {},
      settle: () => {},
    });
    const opened = (complete: boolean) => (
      <LibraryStartupContext.Provider value={startup(complete)}>
        <Grid count={2000} virtualize />
      </LibraryStartupContext.Provider>
    );
    const view = render(opened(false));
    const opening = document.querySelectorAll("[data-library-key]").length;
    expect(opening).toBeGreaterThan(0);
    view.rerender(opened(true));
    const shown = document.querySelectorAll("[data-library-key]").length;
    expect(shown).toBeGreaterThan(opening);
    expect(shown).toBeLessThan(2000);
  });

  it("marks a card scrolled under the pointer as passing until the grid is still", () => {
    vi.useFakeTimers();
    onTestFinished(() => {
      vi.useRealTimers();
    });
    render(<Grid />);
    const scroller = document.querySelector(".library-items")!.parentElement!;
    const [resting, met, next] = ["Card 0", "Card 1", "Card 2"].map((name) => {
      const card = screen.getByText(name);
      card.classList.add("library-model-card");
      return card;
    });
    // A pointer that moves onto a card in a still grid hovers it.
    fireEvent.pointerOver(resting!);
    expect(resting).not.toHaveAttribute("data-passing");
    // The wheel step moves hover before its scroll event arrives. React enters
    // a card from the pointerout of the element the pointer leaves.
    fireEvent.wheel(scroller);
    fireEvent.pointerOut(resting!, { relatedTarget: met });
    expect(met).toHaveAttribute("data-passing");
    expect(resting).not.toHaveAttribute("data-passing");
    act(() => vi.advanceTimersByTime(100));
    fireEvent.scroll(scroller);
    fireEvent.pointerOver(next!);
    act(() => vi.advanceTimersByTime(100));
    expect(met).toHaveAttribute("data-passing");
    expect(next).toHaveAttribute("data-passing");
    act(() => vi.advanceTimersByTime(100));
    expect(met).not.toHaveAttribute("data-passing");
    expect(next).not.toHaveAttribute("data-passing");
  });

  it("keeps a result that fits natively in one native grid", () => {
    render(<Grid count={24} expectedCount={NATIVE_RENDER_LIMIT} virtualize />);
    expect(document.querySelector("[data-library-renderer=native]")).not.toBeNull();
  });

  it("retains the focused card across the virtualization threshold", () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
    const view = render(<Grid count={NATIVE_RENDER_LIMIT} virtualize />);
    act(() => screen.getByRole("link", { name: "Card 0" }).focus());
    expect(screen.getByRole("link", { name: "Card 0" })).toHaveFocus();
    view.rerender(<Grid count={NATIVE_RENDER_LIMIT + 24} virtualize />);
    expect(document.querySelector("[data-library-renderer=virtual]")).not.toBeNull();
    expect(screen.getByRole("link", { name: "Card 0" })).toHaveFocus();
    view.rerender(<Grid count={NATIVE_RENDER_LIMIT} virtualize />);
    expect(screen.getByRole("link", { name: "Card 0" })).toHaveFocus();
  });

  it("leaves focus outside the grid when more cards arrive", () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
    const view = render(
      <>
        <button>Outside</button>
        <Grid count={NATIVE_RENDER_LIMIT} virtualize />
      </>,
    );
    act(() => screen.getByRole("link", { name: "Card 0" }).focus());
    act(() => screen.getByRole("button", { name: "Outside" }).focus());
    view.rerender(
      <>
        <button>Outside</button>
        <Grid count={NATIVE_RENDER_LIMIT + 24} virtualize />
      </>,
    );
    expect(screen.getByRole("button", { name: "Outside" })).toHaveFocus();
  });

  it("lays native cards out in one grid, so a column change keeps each card element", () => {
    render(<Grid />);
    expect(document.querySelectorAll(".library-virtual-row")).toHaveLength(1);
    expect(grid().style.gridTemplateColumns).toBe("repeat(3, 322px)");
    const card = screen.getByText("Card 5").closest("[data-library-key]");

    width = 1250;
    act(() => {
      window.dispatchEvent(new Event(PANE_SETTLED_EVENT));
    });

    expect(screen.getByText("Card 5").closest("[data-library-key]")).toBe(card);
  });

  it("keeps a visible virtual card mounted when it changes rows", () => {
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(900);
    render(<Grid count={2000} virtualize />);
    const card = screen.getByText("Card 3");

    // Widening the grid moves the fourth card from row two into row one.
    width = 1250;
    act(() => window.dispatchEvent(new Event(PANE_SETTLED_EVENT)));

    expect(screen.getByText("Card 3")).toBe(card);
  });

  it("keeps retained card positions untouched when scrolling the grid", () => {
    mockVirtualRows();
    render(<Grid count={2000} virtualize />);
    const scroller = grid().parentElement!.parentElement!;
    const retained = screen.getByText("Card 15").closest("[data-library-key]")!;
    const observer = new MutationObserver(() => {});
    observer.observe(retained, { attributeFilter: ["style"] });

    scroller.scrollTop = 5 * (320 + 16);
    fireEvent.scroll(scroller);

    expect(screen.queryByText("Card 0")).toBeNull();
    expect(screen.getByText("Card 15").closest("[data-library-key]")).toBe(retained);
    expect(observer.takeRecords()).toHaveLength(0);
    observer.disconnect();
  });

  it("keeps the scrolled window mounted while restoring a resized grid", () => {
    mockVirtualRows();
    width = 1250;
    render(<Grid count={2000} virtualize />);
    const root = grid().parentElement!;
    const scroller = root.parentElement!;
    const offset = 30 * (320 + 16) - 10;
    scroller.getBoundingClientRect = () => new DOMRect(0, 0, width, 900);
    root.getBoundingClientRect = () => new DOMRect(0, -offset, width, 200000);
    scroller.scrollTop = offset;
    fireEvent.scroll(scroller);

    // The reading edge is in the gap above card 120. It moves from row
    // 30 to row 40 while the preceding overscan row stays in the window.
    const anchor = screen.getByText("Card 120").closest<HTMLElement>("[data-library-key]")!;
    anchor.getBoundingClientRect = () => {
      const row = grid().style.gridTemplateColumns.startsWith("repeat(4,") ? 30 : 40;
      return new DOMRect(0, row * (320 + 16) - scroller.scrollTop, 300, 320);
    };
    const preceding = screen.getByText("Card 108");
    const last = screen.getByText("Card 128");
    width = 1000;
    act(() => window.dispatchEvent(new Event(PANE_SETTLED_EVENT)));

    expect(scroller.scrollTop).toBe(40 * (320 + 16) - 10);
    expect(screen.getByText("Card 128")).toBe(last);
    expect(screen.getByText("Card 108")).toBe(preceding);
    expect(screen.queryByText("Card 90")).toBeNull();
  });

  it("lays out new tracks from measured rows while the grid is still scrolling", () => {
    mockVirtualRows(() => (width === 500 ? 480 : 320));
    render(<Grid count={2000} virtualize />);
    const root = grid().parentElement!;
    const scroller = root.parentElement!;
    scroller.scrollTop = 30 * (320 + 16);
    fireEvent.scroll(scroller);

    // One column of taller cards. An estimated layout would place the restored
    // card thousands of pixels away from where its measured row ends up.
    width = 500;
    act(() => window.dispatchEvent(new Event(PANE_SETTLED_EVENT)));

    expect(root).toHaveStyle({ height: `${2000 * (480 + 16) - 16}px` });
  });

  it("keeps Collections tracks fixed while the workspace is moving", () => {
    render(<Grid />);
    document.documentElement.dataset.paneMoving = "";
    width = 1250;

    act(() => window.dispatchEvent(new Event(PANE_SETTLED_EVENT)));

    expect(grid().style.gridTemplateColumns).toBe("repeat(3, 322px)");
    expect(flights.size).toBe(0);
  });

  it("keeps a collapsed strip on one row after its tracks narrow", () => {
    width = 1250;
    render(<Grid singleRow />);
    expect(screen.getByRole("link", { name: "Card 3" })).toBeVisible();
    width = 1000;

    act(() => window.dispatchEvent(new Event(PANE_SETTLED_EVENT)));

    expect(grid().style.gridTemplateColumns).toBe("repeat(3, 322px)");
    expect(screen.queryByRole("link", { name: "Card 3" })).toBeNull();
  });

  it("fades a newly visible card on close within the same column count", () => {
    render(
      <>
        <aside id="model-drawer" />
        <Grid />
      </>,
    );
    const scroller = enableCardMotion();
    const card = screen.getByText("Card 2").closest("[data-library-key]")!;
    vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 1100, 500));
    vi.spyOn(document.getElementById("model-drawer")!, "getBoundingClientRect").mockReturnValue(
      new DOMRect(660, 0, 440, 500),
    );
    vi.spyOn(card, "getBoundingClientRect").mockImplementation(() =>
      width === 1000 ? new DOMRect(676, 0, 322, 200) : new DOMRect(706, 0, 337, 200),
    );

    act(() => {
      scroller.dispatchEvent(new InspectorWillMoveEvent("closing"));
      width = 1045;
      window.dispatchEvent(new Event(PANE_SETTLED_EVENT));
    });

    expect(grid().style.gridTemplateColumns).toBe("repeat(3, 337px)");
    expect(flights.get("item:2")).toEqual([
      { opacity: 0.4, transform: "translateY(16px)" },
      { opacity: 1, transform: "none" },
    ]);
  });

  it("slides a card that wraps to the previous row on close", () => {
    render(<Grid />);
    const scroller = enableCardMotion();
    const card = screen.getByText("Card 3").closest("[data-library-key]")!;
    vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 1250, 500));
    vi.spyOn(card, "getBoundingClientRect").mockImplementation(() =>
      width === 1000 ? new DOMRect(0, 216, 322, 200) : new DOMRect(951, 0, 300, 200),
    );

    act(() => {
      scroller.dispatchEvent(new InspectorWillMoveEvent("closing"));
      width = 1250;
      window.dispatchEvent(new Event(PANE_SETTLED_EVENT));
    });

    expect(flights.get("item:3")).toEqual([
      { opacity: 0.65, transform: "translateY(16px)" },
      { opacity: 1, transform: "none" },
    ]);
  });

  it("preserves collection card width when the sidebar changes how many columns fit", () => {
    let paneWidth = 0;
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(
      function (this: HTMLElement) {
        return this.hasAttribute("data-collections-pane") ? paneWidth : width;
      },
    );
    width = 1150;
    render(
      <>
        <aside data-collections-pane />
        <Grid keepCollectionCardWidth />
      </>,
    );
    expect(grid().style.gridTemplateColumns).toBe("repeat(3, 372px)");
    for (const sidebarOpen of [true, false]) {
      paneWidth = sidebarOpen ? 320 : 0;
      width = 1150 - paneWidth;
      act(() => window.dispatchEvent(new Event(PANE_SETTLED_EVENT)));
      expect(grid().style.gridTemplateColumns).toBe(`repeat(${sidebarOpen ? 2 : 3}, 372px)`);
    }
  });

  it("keeps the viewport at the top when a lower grid changes width", async () => {
    render(<Grid />);
    const card = screen.getByText("Card 0").closest("[data-library-key]")!;
    const scroller = grid().closest("[data-library-renderer]")!.parentElement!;
    vi.spyOn(card, "getBoundingClientRect").mockImplementation(
      () =>
        new DOMRect(
          0,
          grid().style.gridTemplateColumns === "repeat(3, 322px)" ? 200 : 360,
          300,
          200,
        ),
    );
    width = 1250;
    act(() => {
      window.dispatchEvent(new Event(PANE_SETTLED_EVENT));
    });
    await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())));
    expect(scroller.scrollTop).toBe(0);
  });

  it("retains the first visible card when the reading edge is in a row gap", async () => {
    render(<Grid />);
    const root = grid().closest("[data-library-renderer]")!;
    const scroller = root.parentElement!;
    const card = screen.getByText("Card 0").closest("[data-library-key]")!;
    vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 100, 1250, 700));
    vi.spyOn(root, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 40, 1000, 1000));
    vi.spyOn(card, "getBoundingClientRect").mockImplementation(
      () =>
        new DOMRect(
          0,
          grid().style.gridTemplateColumns === "repeat(3, 322px)" ? 108 : 208,
          300,
          240,
        ),
    );
    scroller.scrollTop = 200;
    // Record the grid's offset in the scroller before the width changes.
    act(() => window.dispatchEvent(new Event(PANE_SETTLED_EVENT)));

    width = 1250;
    act(() => window.dispatchEvent(new Event(PANE_SETTLED_EVENT)));
    await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())));

    expect(scroller.scrollTop).toBe(300);
  });
});
