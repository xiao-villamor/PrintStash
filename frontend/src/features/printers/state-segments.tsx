import { useChartEntrance } from "@/lib/use-chart-entrance";
import { useId, useMemo, useState, type PointerEvent } from "react";
import { currentLocale, uiText } from "@/lib/locale";
import { STATES, stateTimeline, type PrinterState, type StateInterval } from "./state-timeline";

const styles = {
  printing: "bg-chart-1",
  paused: "bg-chart-2",
  idle: "bg-state-idle",
  offline: "bg-state-offline",
} as const;
function label(state: PrinterState) {
  if (state === null) return uiText("No data");
  const names = {
    printing: "Printing",
    paused: "Paused",
    idle: "Idle",
    offline: "Offline",
  } as const;
  return uiText(names[state]);
}
function Swatch({ state }: { state: PrinterState }) {
  return (
    <span
      aria-hidden
      className={`h-3 w-5 shrink-0 rounded-[2px] ${state ? styles[state] : "border border-border bg-card"}`}
    />
  );
}
export function StateLegend() {
  return (
    <span className="flex flex-wrap gap-x-4 gap-y-1">
      {[...STATES, null].map((state) => (
        <span className="inline-flex items-center gap-1.5" key={state ?? "missing"}>
          <Swatch state={state} />
          {label(state)}
        </span>
      ))}
    </span>
  );
}

function exactDuration(ms: number) {
  const unit = (value: number, unit: string) =>
    new Intl.NumberFormat(currentLocale(), { style: "unit", unit, unitDisplay: "short" }).format(
      value,
    );
  const hours = Math.floor(ms / 3600000);
  const minutes = Math.floor(ms / 60000) % 60;
  const seconds = (ms % 60000) / 1000;
  return [
    hours && unit(hours, "hour"),
    minutes && unit(minutes, "minute"),
    seconds && unit(seconds, "second"),
  ]
    .filter(Boolean)
    .join(" ");
}

export function StateSegments({
  name,
  intervals,
  from,
  to,
  ticks,
  tz,
}: {
  name: string;
  intervals: readonly StateInterval[];
  from: number;
  to: number;
  ticks: number[];
  tz: string;
}) {
  const trace = useChartEntrance("chart-draw");
  const segments = useMemo(() => stateTimeline(intervals, from, to), [intervals, from, to]);
  const [selection, setSelection] = useState<{ index: number; position: number } | null>(null);
  const id = useId();
  const selected = selection && segments[selection.index];
  const at = (instant: number) => (100 * (instant - from)) / (to - from);
  const locale = currentLocale();
  const date = useMemo(
    () =>
      new Intl.DateTimeFormat(locale, {
        timeZone: tz,
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
        second: "2-digit",
      }),
    [locale, tz],
  );
  function select(index: number) {
    const item = segments[index];
    if (item) setSelection({ index, position: at((item.startsAt + item.endsAt) / 2) });
  }
  function pointAt(index: number, event: PointerEvent<HTMLSpanElement>) {
    const rect = event.currentTarget.parentElement!.getBoundingClientRect();
    setSelection({ index, position: (100 * (event.clientX - rect.left)) / rect.width });
  }
  return (
    <div className="relative min-w-0">
      <div
        role="group"
        aria-label={uiText("fleet.activityOf", { name, summary: uiText("fleet.activity") })}
        aria-describedby={selected ? id : undefined}
        tabIndex={0}
        className={`relative h-9 overflow-hidden rounded-md ring-1 ring-border focus-visible:ring-2 focus-visible:ring-ring ${trace.className}`}
        onAnimationEnd={trace.onAnimationEnd}
        onFocus={() => {
          if (!selection) select(0);
        }}
        onBlur={() => setSelection(null)}
        onPointerLeave={(event) => {
          // Touch leaves the track as soon as the finger lifts. Keep that
          // reading until another tap, blur or Escape.
          if (event.pointerType !== "touch") setSelection(null);
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") setSelection(null);
          if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
            event.preventDefault();
            select(
              (selection?.index ?? (event.key === "ArrowRight" ? -1 : segments.length)) +
                (event.key === "ArrowRight" ? 1 : -1),
            );
          }
        }}
      >
        {segments.map((item, index) => {
          const { state } = item;
          const active = state === "printing" || state === "paused";
          return (
            <span
              key={item.startsAt}
              data-state={item.state ?? "missing"}
              className={`absolute inset-y-0 ${state ? styles[state] : "bg-card"} ${active ? "z-10" : ""}`}
              style={{
                left: `${at(item.startsAt)}%`,
                width: `${at(item.endsAt) - at(item.startsAt)}%`,
              }}
              onPointerMove={(event) => {
                if (event.pointerType !== "touch") pointAt(index, event);
              }}
              onPointerUp={(event) => {
                if (event.button !== 0) return;
                event.currentTarget.parentElement?.focus({ preventScroll: true });
                pointAt(index, event);
              }}
            >
              {/* A hairline locates subpixel events without widening their time range.
                  Only the transparent pointer target extends past the interval. */}
              {active && (
                <span className="absolute inset-y-0 left-1/2 w-1.5 -translate-x-1/2">
                  <span
                    className={`absolute inset-y-0 left-1/2 w-px -translate-x-1/2 ${styles[state]}`}
                  />
                </span>
              )}
            </span>
          );
        })}
        {ticks.map((tick) => (
          <span
            aria-hidden
            key={tick}
            className="pointer-events-none absolute inset-y-0 w-px bg-muted-foreground/20"
            style={{ left: `${at(tick)}%` }}
          />
        ))}
        {selected && (
          <span
            className="pointer-events-none absolute inset-y-0 z-10 w-px bg-foreground/60"
            style={{ left: `${selection.position}%` }}
          />
        )}
      </div>
      {selected && (
        <div
          role="tooltip"
          id={id}
          aria-live="polite"
          className="pointer-events-none absolute bottom-full z-20 mb-2 w-max max-w-full rounded-md border border-border bg-popover px-3 py-2 text-xs tabular-nums shadow-md"
          style={{
            left: `${selection.position}%`,
            transform: `translateX(-${selection.position}%)`,
          }}
        >
          <div className="flex items-center gap-2 font-medium">
            <Swatch state={selected.state} />
            {label(selected.state)}
            <span className="ms-auto ps-4">
              {exactDuration(selected.endsAt - selected.startsAt)}
            </span>
          </div>
          <div className="mt-1 text-muted-foreground">
            {date.formatRange(selected.startsAt, selected.endsAt)}
          </div>
        </div>
      )}
    </div>
  );
}
