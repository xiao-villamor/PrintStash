import { useCallback, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { defaultRangeExtractor, useVirtualizer, type Range } from "@tanstack/react-virtual";
import { LibraryFilterChoice } from "@/components/library-filter-choice";

const NATIVE_CHOICE_LIMIT = 100;
const ROW_HEIGHT_REM = 1.75;
const OVERSCAN_ROWS = 12;

export type FilterChoice = {
  value: string;
  label: string;
  checked: boolean;
  count?: number;
  select: (checked: boolean) => void;
};

function rootFontSize() {
  return parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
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
  const [rowHeight] = useState(() => ROW_HEIGHT_REM * rootFontSize());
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
    estimateSize: () => rowHeight,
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
    setScrollMargin(
      Math.round(
        list.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop,
      ),
    );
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
            role="listitem"
            aria-setsize={choices.length}
            aria-posinset={index + 1}
            onFocus={() => setLastFocused(choice.value)}
            className={start === null ? undefined : "absolute inset-x-0 top-0 h-7"}
            style={{
              transform: start === null ? undefined : `translateY(${start - scrollMargin}px)`,
            }}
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
