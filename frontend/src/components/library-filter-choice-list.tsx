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
  const [lastFocused, setLastFocused] = useState<string>();
  const windowed = choices.length > NATIVE_CHOICE_LIMIT;
  const focusedIndex = choices.findIndex((choice) => choice.value === lastFocused);
  // oxlint-disable-next-line react/incompatible-library -- Virtualizer is consumed only within this uncompiled renderer.
  const virtualizer = useVirtualizer({
    count: choices.length,
    enabled: windowed,
    getScrollElement: () => scrollRef.current,
    initialOffset: () => scrollRef.current?.scrollTop ?? 0,
    getItemKey: useCallback((index: number) => choices[index]!.value, [choices]),
    estimateSize: () => rowHeight.current,
    measureElement: (row) => {
      const height = row.getBoundingClientRect().height || rowHeight.current;
      if (row === root.current?.firstChild) rowHeight.current = height;
      return height;
    },
    scrollMargin,
    overscan: OVERSCAN_ROWS,
    useFlushSync: false,
    rangeExtractor: useCallback(
      (range: Range) => {
        const focusStops = [focusedIndex - 1, focusedIndex, focusedIndex + 1];
        const drawn = [0, ...focusStops, ...defaultRangeExtractor(range), range.count - 1];
        return [...new Set(drawn)]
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
        list.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop,
      );
    measure();
    const observer = new ResizeObserver(measure);
    for (const section of scroll.children) observer.observe(section);
    return () => observer.disconnect();
  }, [choices, windowed, scrollRef]);

  const row = (index: number, top?: number) => {
    const { value, label, count, checked, select } = choices[index]!;
    return (
      <div
        key={value}
        ref={windowed ? virtualizer.measureElement : undefined}
        data-index={index}
        role="listitem"
        aria-setsize={choices.length}
        aria-posinset={index + 1}
        onFocus={() => setLastFocused(value)}
        className={windowed ? "absolute inset-x-0" : undefined}
        style={{ top }}
      >
        <LibraryFilterChoice label={label} count={count} checked={checked} onChange={select} />
      </div>
    );
  };

  return (
    <div
      ref={root}
      role="list"
      className="relative"
      style={{ height: windowed ? virtualizer.getTotalSize() : undefined }}
    >
      {windowed
        ? virtualizer.getVirtualItems().map(({ index, start }) => row(index, start - scrollMargin))
        : choices.map((_, index) => row(index))}
    </div>
  );
}
