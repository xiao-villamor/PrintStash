/** Draws a printer's state timeline with the shared palette. */
import { knownUiText, uiText } from "@/lib/locale";
import { STATE_COLOR, stateTimeline, type KnownState, type StateInterval } from "./state-timeline";

/** The coloured segments of one state track; the caller draws the track. */
export function StateSegments({
  intervals,
  from,
  to,
  describe,
}: {
  intervals: readonly StateInterval[];
  from: number;
  to: number;
  /** Hover text for a segment, after its state name. */
  describe: (startsAt: number, endsAt: number) => string;
}) {
  return stateTimeline(intervals, from, to).map((item) => {
    const label = item.state === null ? uiText("No data") : knownUiText(item.state);
    const active = item.state === "printing" || item.state === "paused";
    const title = `${label} · ${describe(item.startsAt, item.endsAt)}`;
    return (
      <span
        key={`${item.state}-${item.startsAt}`}
        title={title}
        className={`absolute ${active ? "inset-y-0 rounded-sm" : item.state === "idle" ? "inset-y-1.5" : "inset-y-2.5"} ${item.state ? STATE_COLOR[item.state] : ""}`}
        style={{
          left: active ? `min(${100 * item.left}%, 100% - 8px)` : `${100 * item.left}%`,
          // A print of a few minutes still shows on a week.
          width: active ? `max(${100 * item.width}%, 8px)` : `${100 * item.width}%`,
        }}
      >
        <span className="sr-only">{title}</span>
      </span>
    );
  });
}

/** A legend swatch; missing samples use the dashed baseline. */
export function StateSwatch({ state }: { state: KnownState | null }) {
  return (
    <span
      aria-hidden
      className={`shrink-0 ${state ? `size-2.5 rounded-sm ${STATE_COLOR[state]}` : "w-3 border-t border-dashed border-muted-foreground"}`}
    />
  );
}
