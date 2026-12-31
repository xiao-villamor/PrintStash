/*
 * The tab bar behind every sectioned page — model detail, settings, the printer
 * console.
 *
 * It is a hand-rolled ARIA tablist, so the parts a mouse never touches are the
 * parts that break. Roving tabindex is what puts the whole bar on one Tab stop:
 * exactly one button may be reachable, and the arrow keys move between them.
 * Get that wrong and a keyboard user either cannot reach the tabs at all or has to
 * Tab through every one of them to leave the bar.
 *
 * The sliding underline is measured from real layout, which jsdom does not have —
 * so these tests stub `offsetLeft`/`offsetWidth` and assert on the transform the
 * component derives from them. That is the whole of the indicator's contract: it
 * tracks the active tab, it re-measures when the bar reflows, and it disappears
 * when there is no active tab rather than pointing at the wrong one.
 */

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Defined before the module import so `tabs.tsx`'s module-level feature detect
// sees it, exactly as it would in a browser.
const { instances: resizeObservers, delivery: resizeDelivery } = vi.hoisted(() => {
  const instances: { reflow: () => void; disconnected: boolean }[] = [];
  const delivery = { automatic: true };
  class FakeResizeObserver implements ResizeObserver {
    private entry: { reflow: () => void; disconnected: boolean };
    constructor(callback: ResizeObserverCallback) {
      this.entry = { reflow: () => callback([], this), disconnected: false };
      instances.push(this.entry);
    }
    observe() {
      if (delivery.automatic) this.entry.reflow();
    }
    unobserve() {}
    disconnect() {
      this.entry.disconnected = true;
    }
  }
  globalThis.ResizeObserver = FakeResizeObserver;
  return { instances, delivery };
});

import { TabBar } from "../tabs";

const TABS = [
  { key: "overview", label: "Overview" },
  { key: "files", label: "Files" },
  { key: "history", label: "History" },
];

/** jsdom has no layout engine, so the geometry the indicator measures is stubbed. */
const LAYOUT = new Map([
  ["Overview", { left: 0, width: 100 }],
  ["Files", { left: 100, width: 60 }],
  ["History", { left: 160, width: 80 }],
]);
let layout = new Map(LAYOUT);

beforeEach(() => {
  layout = new Map(LAYOUT);
  resizeObservers.length = 0;
  resizeDelivery.automatic = true;
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockImplementation(
    function (this: HTMLElement) {
      return layout.get(this.textContent ?? "")?.left ?? 0;
    },
  );
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(
    function (this: HTMLElement) {
      return layout.get(this.textContent ?? "")?.width ?? 0;
    },
  );
});

afterEach(() => {
  vi.restoreAllMocks();
});

function indicator() {
  return document.querySelector<HTMLElement>('[role="tablist"] > span[aria-hidden]');
}

/** The bar as pages use it: `active` is state the parent owns. */
function ControlledTabBar({ initial = "overview" }: { initial?: string }) {
  const [active, setActive] = useState(initial);
  return <TabBar tabs={TABS} active={active} onChange={setActive} />;
}

describe("TabBar", () => {
  describe("rendering", () => {
    it("renders one tab per item inside a tablist", () => {
      render(<TabBar tabs={TABS} active="overview" onChange={vi.fn<(key: string) => void>()} />);

      expect(screen.getByRole("tablist")).toBeInTheDocument();
      expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
        "Overview",
        "Files",
        "History",
      ]);
    });

    it("marks only the active tab as selected", () => {
      render(<TabBar tabs={TABS} active="files" onChange={vi.fn<(key: string) => void>()} />);

      expect(screen.getAllByRole("tab").map((tab) => tab.getAttribute("aria-selected"))).toEqual([
        "false",
        "true",
        "false",
      ]);
    });

    it("puts the whole bar on a single tab stop", () => {
      render(<TabBar tabs={TABS} active="files" onChange={vi.fn<(key: string) => void>()} />);

      expect(screen.getAllByRole("tab").map((tab) => tab.tabIndex)).toEqual([-1, 0, -1]);
    });

    it("keeps the first visible tab keyboard reachable when selection is elsewhere", () => {
      render(<TabBar tabs={TABS} active={null} onChange={vi.fn<(key: string) => void>()} />);

      expect(screen.getAllByRole("tab").map((tab) => tab.tabIndex)).toEqual([0, -1, -1]);
      expect(screen.queryByRole("tab", { selected: true })).toBeNull();
    });

    it("applies the active class only to the active tab", () => {
      render(
        <TabBar
          tabs={TABS}
          active="files"
          onChange={vi.fn<(key: string) => void>()}
          tabClassName="tab"
          activeTabClassName="tab-on"
        />,
      );

      expect(screen.getByRole("tab", { name: "Files" })).toHaveClass("tab", "tab-on");
      expect(screen.getByRole("tab", { name: "Overview" })).not.toHaveClass("tab-on");
    });
  });

  describe("selection", () => {
    it("reports the key of a clicked tab", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={TABS} active="overview" onChange={onChange} />);

      fireEvent.click(screen.getByRole("tab", { name: "History" }));

      expect(onChange).toHaveBeenCalledWith("history");
    });

    it("moves to the next tab on ArrowRight", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={TABS} active="overview" onChange={onChange} />);

      fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });

      expect(onChange).toHaveBeenCalledWith("files");
    });

    it("wraps past the last tab to the first", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={TABS} active="history" onChange={onChange} />);

      fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });

      expect(onChange).toHaveBeenCalledWith("overview");
    });

    it("moves to the previous tab on ArrowLeft", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={TABS} active="files" onChange={onChange} />);

      fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowLeft" });

      expect(onChange).toHaveBeenCalledWith("overview");
    });

    it("wraps before the first tab to the last", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={TABS} active="overview" onChange={onChange} />);

      fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowLeft" });

      expect(onChange).toHaveBeenCalledWith("history");
    });

    it("keeps an arrow key from scrolling the page", () => {
      render(<TabBar tabs={TABS} active="overview" onChange={vi.fn<(key: string) => void>()} />);

      const notCancelled = fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });

      expect(notCancelled).toBe(false);
    });

    it("leaves keys it does not own to the browser", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={TABS} active="overview" onChange={onChange} />);

      const notCancelled = fireEvent.keyDown(screen.getByRole("tablist"), { key: "Home" });

      expect(notCancelled).toBe(true);
      expect(onChange).not.toHaveBeenCalled();
    });

    it("moves to the last visible tab when the active tab is absent", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={TABS} active="hidden" onChange={onChange} />);

      fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowLeft" });

      expect(screen.getByRole("tab", { name: "History" })).toHaveFocus();
      expect(onChange).toHaveBeenCalledWith("history");
    });

    it.each([
      { key: "ArrowRight", target: "Files" },
      { key: "ArrowLeft", target: "History" },
    ])("focuses $target before a delayed selection commits", ({ key, target }) => {
      vi.useFakeTimers();
      try {
        const onChange = vi.fn<(key: string) => void>();
        render(<TabBar tabs={TABS} active="overview" onChange={onChange} />);
        screen.getByRole("tab", { name: "Overview" }).focus();

        fireEvent.keyDown(screen.getByRole("tablist"), { key });
        vi.advanceTimersToNextFrame();

        expect(screen.getByRole("tab", { name: target })).toHaveFocus();
        expect(onChange).toHaveBeenCalledWith(target.toLowerCase());
      } finally {
        vi.useRealTimers();
      }
    });

    it("continues from the focused tab before selection commits", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={TABS} active="overview" onChange={onChange} />);
      screen.getByRole("tab", { name: "Overview" }).focus();

      fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });
      fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });

      expect(screen.getByRole("tab", { name: "History" })).toHaveFocus();
      expect(onChange).toHaveBeenLastCalledWith("history");
    });

    it("leaves arrow keys alone when no tabs are available", () => {
      const onChange = vi.fn<(key: string) => void>();
      render(<TabBar tabs={[]} active="overview" onChange={onChange} />);

      const notCancelled = fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });

      expect(notCancelled).toBe(true);
      expect(onChange).not.toHaveBeenCalled();
    });

    it("carries focus to the tab an arrow key selected", () => {
      vi.useFakeTimers();
      try {
        render(<ControlledTabBar />);

        fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });
        vi.advanceTimersToNextFrame();

        expect(screen.getByRole("tab", { name: "Files" })).toHaveFocus();
      } finally {
        vi.useRealTimers();
      }
    });
  });

  describe("indicator", () => {
    it("waits for native layout before positioning the first indicator", () => {
      resizeDelivery.automatic = false;
      render(<TabBar tabs={TABS} active="files" onChange={vi.fn<(key: string) => void>()} />);

      expect(indicator()).toBeNull();
      expect(
        Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetWidth")?.get,
      ).not.toHaveBeenCalled();

      act(() => resizeObservers.at(-1)?.reflow());

      expect(indicator()).toHaveStyle({ transform: "translateX(100px) scaleX(60)" });
    });

    it("sits under the active tab", () => {
      render(<TabBar tabs={TABS} active="files" onChange={vi.fn<(key: string) => void>()} />);

      expect(indicator()).toHaveStyle({ transform: "translateX(100px) scaleX(60)" });
    });

    it("insets by the requested amount on both sides", () => {
      render(
        <TabBar
          tabs={TABS}
          active="files"
          onChange={vi.fn<(key: string) => void>()}
          indicatorInset={8}
        />,
      );

      expect(indicator()).toHaveStyle({ transform: "translateX(108px) scaleX(44)" });
    });

    it("never inverts on a tab narrower than its inset", () => {
      render(
        <TabBar
          tabs={TABS}
          active="files"
          onChange={vi.fn<(key: string) => void>()}
          indicatorInset={40}
        />,
      );

      expect(indicator()).toHaveStyle({ transform: "translateX(140px) scaleX(0)" });
    });

    it("follows the active tab when it changes", () => {
      const { rerender } = render(
        <TabBar tabs={TABS} active="files" onChange={vi.fn<(key: string) => void>()} />,
      );

      rerender(<TabBar tabs={TABS} active="history" onChange={vi.fn<(key: string) => void>()} />);

      expect(indicator()).toHaveStyle({ transform: "translateX(160px) scaleX(80)" });
    });

    it("re-measures when the bar reflows", () => {
      render(<TabBar tabs={TABS} active="files" onChange={vi.fn<(key: string) => void>()} />);

      layout.set("Files", { left: 240, width: 90 });
      act(() => {
        resizeObservers.at(-1)?.reflow();
      });

      expect(indicator()).toHaveStyle({ transform: "translateX(240px) scaleX(90)" });
    });

    it("disappears when no tab is active", () => {
      render(<TabBar tabs={TABS} active="nothing" onChange={vi.fn<(key: string) => void>()} />);

      expect(indicator()).toBeNull();
    });

    it("stays hidden when the caller suppresses it", () => {
      render(
        <TabBar
          tabs={TABS}
          active="files"
          onChange={vi.fn<(key: string) => void>()}
          showIndicator={false}
        />,
      );

      expect(indicator()).toBeNull();
    });

    it("stops observing the bar when it unmounts", () => {
      const { unmount } = render(
        <TabBar tabs={TABS} active="files" onChange={vi.fn<(key: string) => void>()} />,
      );

      unmount();

      expect(resizeObservers.at(-1)?.disconnected).toBe(true);
    });
  });

  describe("overflow fade", () => {
    function strip(scrollWidth: number, clientWidth: number) {
      render(
        <TabBar
          variant="framed"
          tabs={TABS}
          active="files"
          onChange={vi.fn<(key: string) => void>()}
        />,
      );
      const list = screen.getByRole("tablist");
      Object.defineProperty(list, "scrollWidth", { configurable: true, value: scrollWidth });
      Object.defineProperty(list, "clientWidth", { configurable: true, value: clientWidth });
      return list;
    }

    it("fades the right edge while more tabs wait beyond it", () => {
      const list = strip(600, 300);

      act(() => resizeObservers.at(-1)?.reflow());

      expect(list).toHaveAttribute("data-more-after", "true");
      expect(list).not.toHaveAttribute("data-more-before");
    });

    it("fades the left edge once the strip is scrolled, then both edges mid-way", () => {
      const list = strip(600, 300);
      act(() => resizeObservers.at(-1)?.reflow());

      list.scrollLeft = 100;
      act(() => {
        fireEvent.scroll(list);
      });
      expect(list).toHaveAttribute("data-more-before", "true");
      expect(list).toHaveAttribute("data-more-after", "true");

      list.scrollLeft = 300;
      act(() => {
        fireEvent.scroll(list);
      });
      expect(list).toHaveAttribute("data-more-before", "true");
      expect(list).not.toHaveAttribute("data-more-after");
    });

    it("does not fade a strip that fits", () => {
      const list = strip(300, 300);

      act(() => resizeObservers.at(-1)?.reflow());

      expect(list).not.toHaveAttribute("data-more-after");
      expect(list).not.toHaveAttribute("data-more-before");
    });
  });

  describe("section variant", () => {
    it("underlines the label rather than its hover pill", () => {
      layout.set("History", { left: 40, width: 96 });

      render(
        <TabBar
          variant="section"
          label="Printer detail"
          tabs={[
            { key: "history", label: "History" },
            { key: "files", label: "Files" },
          ]}
          active="history"
          onChange={vi.fn<(key: string) => void>()}
        />,
      );

      expect(screen.getByRole("tablist", { name: "Printer detail" })).toBeVisible();
      expect(indicator()).toHaveStyle({ transform: "translateX(48px) scaleX(80)" });
    });
  });

  describe("overflow menu", () => {
    const PAGES = ["Overview", "Rankings", "Time series", "Insights", "Costs"].map((label) => ({
      key: label.toLowerCase(),
      label,
    }));
    let stripWidth = 600;

    beforeEach(() => {
      stripWidth = 600;
      PAGES.forEach(({ label }, index) => layout.set(label, { left: index * 120, width: 120 }));
      vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(() => stripWidth);
      vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(300);
    });

    function PageTabs({ initial = "overview" }: { initial?: string }) {
      const [active, setActive] = useState(initial);
      return (
        <TabBar
          variant="framed"
          overflowLabel="All sections"
          tabs={PAGES}
          active={active}
          onChange={setActive}
        />
      );
    }

    it("opens every destination from the named menu", () => {
      render(<PageTabs />);

      fireEvent.click(screen.getByRole("button", { name: "All sections" }));

      const options = within(screen.getByRole("menu", { name: "All sections" })).getAllByRole(
        "menuitemradio",
      );
      expect(options.map((option) => option.textContent)).toEqual(PAGES.map(({ label }) => label));
      expect(options.map((option) => option.getAttribute("aria-checked"))).toEqual([
        "true",
        "false",
        "false",
        "false",
        "false",
      ]);
    });

    it("moves focus to the tab chosen from the menu", () => {
      render(<PageTabs />);
      fireEvent.click(screen.getByRole("button", { name: "All sections" }));

      fireEvent.click(screen.getByRole("menuitemradio", { name: "Costs" }));

      expect(screen.getByRole("tab", { name: "Costs", selected: true })).toHaveFocus();
      expect(screen.getByRole("button", { name: "All sections" })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
    });

    it("hands focus to the active tab when the strip starts to fit", () => {
      render(<PageTabs />);
      screen.getByRole("button", { name: "All sections" }).focus();

      stripWidth = 300;
      act(() => resizeObservers.at(-1)?.reflow());

      expect(screen.queryByRole("button", { name: "All sections" })).toBeNull();
      expect(screen.getByRole("tab", { name: "Overview" })).toHaveFocus();
    });

    it("leaves focus alone when the menu disappears without it", () => {
      render(<PageTabs />);

      stripWidth = 300;
      act(() => resizeObservers.at(-1)?.reflow());

      expect(screen.queryByRole("button", { name: "All sections" })).toBeNull();
      expect(document.body).toHaveFocus();
    });

    it("centres a deep-linked tab that starts outside the strip", () => {
      render(<PageTabs initial="insights" />);

      expect(screen.getByRole("tablist").scrollLeft).toBe(360 - (300 - 120) / 2);
    });

    it("needs no menu for four destinations", () => {
      render(
        <TabBar
          variant="framed"
          overflowLabel="All sections"
          tabs={PAGES.slice(0, 4)}
          active="overview"
          onChange={vi.fn<(key: string) => void>()}
        />,
      );

      expect(screen.queryByRole("button", { name: "All sections" })).toBeNull();
    });
  });
});
