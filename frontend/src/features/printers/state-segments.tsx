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
        className={`absolute ${active ? "inset-y-1 rounded-sm" : "inset-y-0"} ${item.state ? STATE_COLOR[item.state] : ""}`}
        style={{
          left: `${100 * item.left}%`,
          // A print of a few minutes still shows on a week.
          width: active ? `max(${100 * item.width}%, 3px)` : `${100 * item.width}%`,
        }}
      >
        <span className="sr-only">{title}</span>
      </span>
    );
  });
}

/** A legend swatch; no state is the empty, bordered track. */
export function StateSwatch({ state }: { state: KnownState | null }) {
  return (
    <span
      aria-hidden
      className={`size-3 shrink-0 rounded-sm border border-border ${state ? STATE_COLOR[state] : ""}`}
    />
  );
}
