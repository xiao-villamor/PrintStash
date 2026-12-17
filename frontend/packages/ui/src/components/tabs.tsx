"use client";

import {
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Check, List } from "lucide-react";

import { cn } from "../lib/utils";
import { Button } from "./button";
import { DropdownMenu } from "./dropdown-menu";

export type TabItem<K extends string = string> = { key: K; label: ReactNode };

/**
 * Feature detection: ResizeObserver is absent during SSR and in bare Node test
 * environments, where the indicator simply stays at its measured position.
 */
const canObserveResize = "ResizeObserver" in globalThis;

/**
 * Two navigation levels, two looks (DESIGN.md "Choose the level before the
 * control"). `framed` switches peer views of a page: a bordered inset frame
 * with a neutral `accent` fill on the active tab. `section` switches a region
 * inside that page: plain labels on the region's top rule with an underline
 * under the active one, so it never reads as a second row of page tabs.
 * Callers pass only layout classes (`w-full`, `self-start`, `overflow-x-auto`).
 */
const TAB_FRAME_CLASS =
  "relative inline-flex max-w-full gap-0.5 overflow-x-auto rounded-lg border border-border bg-card p-0.75";
const TAB_CLASS =
  "inline-flex h-7.5 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-3 text-sm font-medium text-muted-foreground transition-[color,background-color] duration-press hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";
const TAB_ACTIVE_CLASS = "bg-accent text-accent-foreground hover:text-accent-foreground";
const SECTION_LIST_CLASS = "relative -mx-2 flex max-w-full gap-1 overflow-x-auto";
// The section tab is the full rule height so the underline sits on the rule,
// but its hover fill and keyboard ring wrap only the label, as a compact pill.
const SECTION_TAB_CLASS =
  "group inline-flex h-11 shrink-0 items-center whitespace-nowrap text-sm font-medium text-muted-foreground transition-[color] duration-press hover:text-foreground focus-visible:outline-none";
const SECTION_LABEL_CLASS =
  "inline-flex items-center gap-1.5 rounded-md px-2 py-1 transition-[background-color] duration-press group-hover:bg-muted group-focus-visible:ring-2 group-focus-visible:ring-ring";
/** The underline matches the label's text, inside the pill's padding. */
const SECTION_UNDERLINE_INSET = 8;
const SECTION_ACTIVE_CLASS = "text-foreground";

export interface TabBarProps<K extends string> {
  variant?: "framed" | "section";
  /** Names the tab list, so two lists on one page can be told apart. */
  label?: string;
  /** Offer all page destinations from a named menu when the strip overflows. */
  overflowLabel?: string;
  tabs: TabItem<K>[];
  active: K | null;
  onChange: (key: K) => void;
  className?: string;
  tabClassName?: string;
  activeTabClassName?: string;
  indicatorInset?: number;
  /** Disable when the active tab already has a filled selected state. */
  showIndicator?: boolean;
}

/** ARIA tablist with roving tabindex and a measured active underline. */
export function TabBar<K extends string>({
  variant,
  label,
  overflowLabel,
  tabs,
  active,
  onChange,
  className,
  tabClassName,
  activeTabClassName,
  indicatorInset = 0,
  showIndicator = true,
}: TabBarProps<K>) {
  const framed = variant === "framed";
  const section = variant === "section";
  const inset = section ? SECTION_UNDERLINE_INSET : indicatorInset;
  const listRef = useRef<HTMLDivElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const withMenu = framed && !!overflowLabel && tabs.length > 4;
  const [needsMenu, setNeedsMenu] = useState(false);
  const [moreAfter, setMoreAfter] = useState(false);
  const [moreBefore, setMoreBefore] = useState(false);
  const [indicator, setIndicator] = useState<{
    left: number;
    width: number;
  } | null>(null);

  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    // A strip wider than its box fades at the cut edge so clipped tabs read as "more".
    const measureOverflow = () => {
      setMoreAfter(list.scrollWidth - list.clientWidth - list.scrollLeft > 2);
      setMoreBefore(list.scrollLeft > 2);
    };
    list.addEventListener("scroll", measureOverflow, { passive: true });
    const stopScroll = () => list.removeEventListener("scroll", measureOverflow);
    const measure = () => {
      const el = list.querySelector<HTMLElement>('[data-active="true"]');
      if (withMenu && list.parentElement) {
        // Compare with the whole row. The menu takes up space itself and
        // must disappear as soon as the strip would fit without it.
        const overflow = list.scrollWidth > list.parentElement.clientWidth;
        const trigger = menuButton.current;
        if (
          !overflow &&
          trigger &&
          (document.activeElement === trigger || trigger.ariaExpanded === "true")
        ) {
          el?.focus();
        }
        setNeedsMenu(overflow);
      }
      if (el) {
        const left = el.offsetLeft;
        const width = el.offsetWidth;
        // Deep links and rotation can select a tab outside the visible strip.
        // Scroll only the strip so the page keeps its vertical reading position.
        if (
          list.scrollWidth > list.clientWidth &&
          (left < list.scrollLeft + 28 || left + width > list.scrollLeft + list.clientWidth - 28)
        ) {
          list.scrollLeft = Math.max(0, left - (list.clientWidth - width) / 2);
        }
        setIndicator({ left, width });
      } else setIndicator(null);
      measureOverflow();
    };
    if (!canObserveResize) {
      measure();
      return stopScroll;
    }
    // Initial observation arrives after layout and before paint. Measuring in
    // this layout effect forced the whole library to lay out during commit.
    const ro = new ResizeObserver(measure);
    ro.observe(list);
    if (withMenu && list.parentElement) ro.observe(list.parentElement);
    // Translating a label can shift the active tab without resizing the strip.
    list.querySelectorAll('[role="tab"]').forEach((tab) => ro.observe(tab));
    return () => {
      stopScroll();
      ro.disconnect();
    };
  }, [active, tabs.length, withMenu]);

  const activeIndex = tabs.findIndex((tab) => tab.key === active);

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const buttons = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
    if (buttons.length === 0) return;
    e.preventDefault();
    const focused = buttons.findIndex((button) => button === document.activeElement);
    const index = focused >= 0 ? focused : activeIndex;
    const next =
      e.key === "ArrowRight"
        ? (index + 1) % tabs.length
        : index < 0
          ? tabs.length - 1
          : (index - 1 + tabs.length) % tabs.length;
    // Route-backed selection can commit later. Move focus to the requested
    // button now, rather than reading the old active tab on the next frame.
    buttons[next].focus();
    onChange(tabs[next].key);
  }

  const strip = (
    <div
      ref={listRef}
      role="tablist"
      aria-label={label}
      onKeyDown={onKeyDown}
      data-more-after={moreAfter ? "true" : undefined}
      data-more-before={moreBefore ? "true" : undefined}
      className={cn(
        framed ? TAB_FRAME_CLASS : section ? SECTION_LIST_CLASS : "relative flex",
        framed &&
          tabs.length === 4 &&
          "@max-[33rem]/page:grid @max-[33rem]/page:w-full @max-[33rem]/page:grid-cols-2",
        moreAfter &&
          !moreBefore &&
          "[mask-image:linear-gradient(to_right,black_calc(100%-28px),transparent)]",
        moreBefore && !moreAfter && "[mask-image:linear-gradient(to_right,transparent,black_28px)]",
        moreBefore &&
          moreAfter &&
          "[mask-image:linear-gradient(to_right,transparent,black_28px,black_calc(100%-28px),transparent)]",
        withMenu &&
          "min-w-0 @max-[30rem]/page:w-full @max-[30rem]/page:snap-x @max-[30rem]/page:snap-mandatory @max-[30rem]/page:scroll-px-0.75 @max-[30rem]/page:gap-0 @max-[30rem]/page:[mask-image:none] @max-[30rem]/page:[scrollbar-width:none]",
        className,
      )}
    >
      {tabs.map((tab, index) => {
        const isActive = tab.key === active;
        return (
          <button
            key={tab.key}
            type="button"
            role="tab"
            aria-selected={isActive}
            tabIndex={isActive || (activeIndex < 0 && index === 0) ? 0 : -1}
            data-active={isActive ? "true" : undefined}
            onClick={() => onChange(tab.key)}
            className={cn(
              framed && TAB_CLASS,
              withMenu &&
                "@max-[30rem]/page:h-auto @max-[30rem]/page:min-h-9 @max-[30rem]/page:basis-1/2 @max-[30rem]/page:snap-start @max-[30rem]/page:justify-center @max-[30rem]/page:px-1 @max-[30rem]/page:text-field @max-[30rem]/page:whitespace-normal @max-[30rem]/page:text-balance @max-[30rem]/page:wrap-anywhere",
              framed &&
                tabs.length <= 4 &&
                "@max-[33rem]/page:h-auto @max-[33rem]/page:min-h-9 @max-[33rem]/page:shrink @max-[33rem]/page:justify-center @max-[33rem]/page:px-2 @max-[33rem]/page:text-field @max-[33rem]/page:whitespace-normal @max-[33rem]/page:text-balance",
              framed &&
                (tabs.length === 2 || tabs.length === 4) &&
                "@max-[21rem]/page:px-1 @max-[21rem]/page:gap-1",
              framed &&
                tabs.length === 4 &&
                "@max-[33rem]/page:wrap-anywhere @max-[21rem]/page:text-xs @max-[21rem]/page:px-0.5",
              section && SECTION_TAB_CLASS,
              tabClassName,
              isActive && (framed ? TAB_ACTIVE_CLASS : section ? SECTION_ACTIVE_CLASS : null),
              isActive && activeTabClassName,
            )}
          >
            {section ? <span className={SECTION_LABEL_CLASS}>{tab.label}</span> : tab.label}
          </button>
        );
      })}
      {showIndicator && !framed && indicator && (
        <span
          aria-hidden
          className="absolute bottom-0 left-0 h-0.5 w-px origin-left bg-foreground"
          style={{
            transform: `translateX(${indicator.left + inset}px) scaleX(${Math.max(0, indicator.width - inset * 2)})`,
          }}
        />
      )}
    </div>
  );

  if (!withMenu) return strip;
  return (
    <div className="flex min-w-0 items-center gap-2">
      {needsMenu && (
        <TabMenu
          buttonRef={menuButton}
          label={overflowLabel}
          tabs={tabs}
          active={active}
          onSelect={(index) => {
            listRef.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[index]?.focus();
            onChange(tabs[index].key);
          }}
        />
      )}
      {strip}
    </div>
  );
}

function TabMenu<K extends string>({
  buttonRef,
  label,
  tabs,
  active,
  onSelect,
}: {
  buttonRef: RefObject<HTMLButtonElement | null>;
  label: string;
  tabs: TabItem<K>[];
  active: K | null;
  onSelect: (index: number) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      aria-label={label}
      portal
      align="start"
      className="shrink-0"
      trigger={
        <Button
          ref={buttonRef}
          type="button"
          variant="outline"
          size="icon"
          className="size-11"
          data-menu-trigger
          aria-label={label}
          aria-expanded={open}
          aria-haspopup="menu"
          onClick={() => setOpen(!open)}
        >
          <List className="size-4" aria-hidden />
        </Button>
      }
      contentClassName="w-64 max-w-[calc(100vw-1rem)] border border-border bg-popover p-1 text-popover-foreground shadow-md"
    >
      {tabs.map((tab, index) => (
        <button
          key={tab.key}
          role="menuitemradio"
          type="button"
          tabIndex={-1}
          aria-checked={tab.key === active}
          className="flex min-h-11 w-full items-center justify-between gap-2 rounded-md px-3 text-start text-sm wrap-anywhere hover:bg-popover-hover focus-visible:bg-popover-hover focus-visible:outline-none"
          onClick={() => {
            setOpen(false);
            onSelect(index);
          }}
        >
          {tab.label}
          {tab.key === active && <Check className="size-4 shrink-0" aria-hidden />}
        </button>
      ))}
    </DropdownMenu>
  );
}
