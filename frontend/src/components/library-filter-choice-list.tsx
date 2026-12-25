import { useCallback, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { defaultRangeExtractor, useVirtualizer, type Range } from "@tanstack/react-virtual";
import { LibraryFilterChoice } from "@/components/library-filter-choice";

const NATIVE_CHOICE_LIMIT = 100;
const ESTIMATED_ROW_HEIGHT = 31;
const OVERSCAN_ROWS = 12;

export type FilterChoice = {
  value: string;
  label: string;
  checked: boolean;
  count?: number;
  select: (checked: boolean) => void;
};

function measureRow(element: Element, entry: ResizeObserverEntry | undefined) {
  return entry?.borderBoxSize?.[0]?.blockSize ?? element.getBoundingClientRect().height;
}

/** The values of one filter. A long list draws the rows near the reader and keeps every value reachable. */
export function LibraryFilterChoiceList({
  choices,
  scrollRef,
}: {
  choices: readonly FilterChoice[];
  scrollRef: RefObject<HTMLElement | null>;
}) {
  "use no memo";
  const root = useRef<HTMLDivElement>(null);
  const rowHeight = useRef(ESTIMATED_ROW_HEIGHT);
  const [scrollMargin, setScrollMargin] = useState(0);
  const [lastFocused, setLastFocused] = useState<string | null>(null);
  const windowed = choices.length > NATIVE_CHOICE_LIMIT;
  const focusedIndex =
    windowed && lastFocused !== null
      ? choices.findIndex((choice) => choice.value === lastFocused)
      : -1;
  // oxlint-disable-next-line react/incompatible-library -- Virtualizer is consumed only within this uncompiled renderer.
  const virtualizer = useVirtualizer({
    count: choices.length,
    enabled: windowed,
    getScrollElement: () => scrollRef.current,
    initialOffset: () => scrollRef.current?.scrollTop ?? 0,
    getItemKey: useCallback((index: number) => choices[index]!.value, [choices]),
    estimateSize: () => rowHeight.current,
    measureElement: (element, entry) => {
      const height = measureRow(element, entry);
      if (height === 0) return rowHeight.current;
      if (element.getAttribute("data-index") === "0") rowHeight.current = height;
      return height;
    },
    scrollMargin,
    overscan: OVERSCAN_ROWS,
    useFlushSync: false,
    rangeExtractor: useCallback(
      (range: Range) => {
        const focusStops =
          focusedIndex < 0 ? [] : [focusedIndex - 1, focusedIndex, focusedIndex + 1];
        return [...new Set([0, ...focusStops, ...defaultRangeExtractor(range), range.count - 1])]
          .filter((index) => index >= 0 && index < range.count)
          .sort((a, b) => a - b);
      },
      [focusedIndex],
    ),
  });

  useLayoutEffect(() => {
    const list = root.current;
    const scroll = scrollRef.current;
    if (!windowed || !list || !scroll) return;
    const measure = () =>
      setScrollMargin(
        Math.round(
          list.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop,
        ),
      );
    measure();
    const observer = new ResizeObserver(measure);
    for (const section of scroll.children) observer.observe(section);
    return () => observer.disconnect();
  }, [choices, windowed, scrollRef]);

  const rows = windowed
    ? virtualizer.getVirtualItems().map(({ index, start }) => ({ index, start }))
    : choices.map((_, index) => ({ index, start: null }));

  return (
    <div
      ref={root}
      role="list"
      className="relative"
      style={{ height: windowed ? virtualizer.getTotalSize() : undefined }}
    >
      {rows.map(({ index, start }) => {
        const choice = choices[index]!;
        return (
          <div
            key={choice.value}
            ref={start === null ? undefined : virtualizer.measureElement}
            data-index={index}
            role="listitem"
            aria-setsize={choices.length}
            aria-posinset={index + 1}
            onFocus={() => setLastFocused(choice.value)}
            className={start === null ? undefined : "absolute inset-x-0"}
            style={{ top: start === null ? undefined : start - scrollMargin }}
          >
            <LibraryFilterChoice
              label={choice.label}
              count={choice.count}
              checked={choice.checked}
              onChange={choice.select}
            />
          </div>
        );
      })}
    </div>
  );
}
