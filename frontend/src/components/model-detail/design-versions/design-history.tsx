import { GitBranch, GitCompareArrows, Layers, List, CircleCheck, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Localized } from "@/components/ui/localized";
import { comparisonFor } from "@/features/library/design-versions";
import {
  branchTips,
  layoutDesignGraph,
  removableVersion,
  type DesignGraph,
} from "@/features/library/design-graph";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { DesignVersionRead } from "@/types";
import {
  printOutcome,
  slicerEstimate,
  versionDate,
  versionName,
  versionOrigin,
  versionState,
  versionTag,
  versionUse,
  type VersionState,
} from "./version-format";
import { VersionStateChip } from "./version-state-chip";

const ROW = 56;
const LANE = 22;
const GRAPH_PADDING = 16;
/**
 * The graph never grows past this, however many branches are open: lanes
 * draw closer together instead, so each version keeps room for its name.
 */
const GRAPH_MAX_WIDTH = 128;
/** A longer history scrolls within itself; half a row shows there is more. */
const VISIBLE_ROWS = 7.5;
const LANE_STROKES = ["stroke-chart-1", "stroke-chart-3", "stroke-chart-2", "stroke-chart-4"];
const LANE_FILLS = ["fill-chart-1", "fill-chart-3", "fill-chart-2", "fill-chart-4"];

interface GraphGeometry {
  gap: number;
  width: number;
}

function graphGeometry(lanes: number): GraphGeometry {
  const gap =
    lanes > 1 ? Math.min(LANE, (GRAPH_MAX_WIDTH - 2 * GRAPH_PADDING) / (lanes - 1)) : LANE;
  return { gap, width: 2 * GRAPH_PADDING + gap * (lanes - 1) };
}

function laneX(lane: number, { gap }: GraphGeometry) {
  return GRAPH_PADDING + lane * gap;
}

function rowY(row: number) {
  return ROW / 2 + row * ROW;
}

/** Edges travel down their lane and bend only within the first and last row. */
function edgePath(edge: DesignGraph["edges"][number], geometry: GraphGeometry) {
  const x1 = laneX(edge.fromLane, geometry);
  const xv = laneX(edge.viaLane, geometry);
  const x2 = laneX(edge.toLane, geometry);
  const y1 = rowY(edge.childRow);
  const y2 = rowY(edge.parentRow);
  const bend = ROW * 0.8;
  let path = `M ${x1} ${y1}`;
  let y = y1;
  if (xv !== x1) {
    path += ` C ${x1} ${y1 + bend / 2}, ${xv} ${y1 + bend / 2}, ${xv} ${y1 + bend}`;
    y = y1 + bend;
  }
  if (xv !== x2) {
    const start = Math.max(y, y2 - bend);
    path += ` L ${xv} ${start} C ${xv} ${start + bend / 2}, ${x2} ${start + bend / 2}, ${x2} ${y2}`;
  } else {
    path += ` L ${x2} ${y2}`;
  }
  return path;
}

function HistoryGraph({
  graph,
  geometry,
  selectedId,
}: {
  graph: DesignGraph;
  geometry: GraphGeometry;
  selectedId: number | null;
}) {
  const { width } = geometry;
  // Closely packed lanes take a finer line so neighbours stay apart.
  const stroke = geometry.gap < 12 ? 1.5 : 2;
  const height = graph.nodes.length * ROW;
  return (
    <svg
      aria-hidden
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      className="pointer-events-none absolute left-0 top-0"
    >
      {graph.edges.map((edge, index) => (
        <path
          key={index}
          d={edgePath(edge, geometry)}
          fill="none"
          strokeWidth={stroke}
          className={LANE_STROKES[edge.viaLane % LANE_STROKES.length]}
        />
      ))}
      {graph.nodes.map((node) => {
        const selected = node.version.id === selectedId;
        return (
          <circle
            key={node.version.id}
            cx={laneX(node.lane, geometry)}
            cy={rowY(node.row)}
            r={selected ? 6 : 4.5}
            strokeWidth={2}
            className={cn(
              LANE_STROKES[node.lane % LANE_STROKES.length],
              selected ? LANE_FILLS[node.lane % LANE_FILLS.length] : "fill-card",
            )}
          />
        );
      })}
    </svg>
  );
}

function VersionRow({
  version,
  state,
  selected,
  indent,
  tagWidth,
  onSelect,
}: {
  version: DesignVersionRead;
  state: VersionState;
  selected: boolean;
  indent: number;
  tagWidth: string;
  onSelect: () => void;
}) {
  return (
    <li style={{ height: ROW }} className="flex">
      <button
        type="button"
        aria-current={selected ? "true" : undefined}
        onClick={onSelect}
        style={{ paddingInlineStart: indent }}
        className={cn(
          "flex w-full min-w-0 items-center gap-3 rounded-lg border pe-3 text-left transition-colors duration-press focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
          selected ? "border-primary/30 bg-primary/8" : "border-transparent hover:bg-popover-hover",
        )}
      >
        <span
          style={{ minWidth: tagWidth }}
          className={cn(
            "shrink-0 rounded-md px-1.5 py-0.5 text-center font-mono text-xs",
            selected ? "bg-primary/15 text-foreground" : "text-muted-foreground",
          )}
        >
          {versionTag(version)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium text-foreground">
            {version.label || versionTag(version)}
          </span>
          <span className="block truncate text-xs text-muted-foreground">
            {[versionDate(version), versionOrigin(version), versionUse(version)].join(" · ")}
          </span>
        </span>
        <VersionStateChip state={state} />
      </button>
    </li>
  );
}

/** What a version has done and what its G-code expects, each in words. */
export function VersionFacts({ version }: { version: DesignVersionRead }) {
  return (
    <dl className="grid grid-cols-2 gap-4 text-sm">
      <div className="min-w-0">
        <dt className="text-xs text-muted-foreground">{uiText("designVersions.factPrints")}</dt>
        <dd className="mt-1 tabular-nums">{printOutcome(version)}</dd>
      </div>
      <div className="min-w-0">
        <dt className="text-xs text-muted-foreground">{uiText("designVersions.factEstimate")}</dt>
        <dd className="mt-1 tabular-nums">{slicerEstimate(version)}</dd>
      </div>
    </dl>
  );
}

export function DesignHistory({
  versions,
  selected,
  active,
  onSelect,
  onActivate,
  onCompare,
  onViewGcode,
  onRemove,
}: {
  versions: DesignVersionRead[];
  selected: DesignVersionRead;
  active: DesignVersionRead | null;
  onSelect: (version: DesignVersionRead) => void;
  onActivate?: (version: DesignVersionRead) => void;
  onCompare: (left: DesignVersionRead, right: DesignVersionRead) => void;
  onViewGcode: () => void;
  /** Offered only to an editor, for a version nothing depends on. */
  onRemove?: (version: DesignVersionRead) => void;
}) {
  const [view, setView] = useState<"graph" | "list">("graph");
  const graph = useMemo(() => layoutDesignGraph(versions), [versions]);
  const geometry = graphGeometry(graph.lanes);
  const tips = useMemo(() => branchTips(versions), [versions]);
  const indent = view === "graph" ? geometry.width + 8 : 8;
  // Every tag as wide as the longest, so names line up from v9 to v10.
  const digits = String(Math.max(...versions.map((version) => version.number))).length;
  const tagWidth = `calc(${digits + 1}ch + 0.75rem)`;
  const region = useRef<HTMLDivElement>(null);
  const selectedRow = graph.nodes.findIndex((node) => node.version.id === selected.id);
  useEffect(() => {
    // Bring a version chosen elsewhere (the header, a link) into the
    // history's own view, centred between its children and its parents,
    // without moving the page around it. A row already in view stays put.
    const element = region.current;
    if (!element || selectedRow < 0) return;
    const top = selectedRow * ROW;
    const view = element.clientHeight;
    if (top < element.scrollTop || top + ROW > element.scrollTop + view) {
      element.scrollTop = Math.max(0, top - (view - ROW) / 2);
    }
  }, [selectedRow]);
  const pair = comparisonFor(selected, active, versions);
  const compareTarget = pair && (pair.reference.id === selected.id ? pair.compare : pair.reference);
  const activatable = !selected.is_active && onActivate !== undefined;
  return (
    <Localized>
      <section aria-labelledby="design-history-title" className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h2 id="design-history-title" className="text-base font-semibold">
            {uiText("designVersions.history")}
          </h2>
          <div
            role="group"
            aria-label={uiText("designVersions.historyView")}
            className="inline-flex gap-0.5 rounded-lg border border-border bg-card p-0.75"
          >
            {(["graph", "list"] as const).map((option) => (
              <Button
                key={option}
                type="button"
                variant="ghost"
                size="sm"
                aria-pressed={view === option}
                onClick={() => setView(option)}
                className={cn(
                  "h-7 px-2.5",
                  view === option ? "bg-foreground/12 text-foreground" : "text-muted-foreground",
                )}
              >
                {option === "graph" ? (
                  <GitBranch className="size-3.5" aria-hidden />
                ) : (
                  <List className="size-3.5" aria-hidden />
                )}
                {uiText(option === "graph" ? "designVersions.graph" : "designVersions.list")}
              </Button>
            ))}
          </div>
        </div>
        <div
          ref={region}
          data-history-scroll
          style={{ maxHeight: ROW * VISIBLE_ROWS }}
          className="relative overflow-y-auto overscroll-contain"
        >
          <ol aria-label={uiText("designVersions.history")} className="relative">
            {graph.nodes.map(({ version }) => (
              <VersionRow
                key={version.id}
                version={version}
                state={versionState(version, tips.has(version.id))}
                selected={version.id === selected.id}
                indent={indent}
                tagWidth={tagWidth}
                onSelect={() => onSelect(version)}
              />
            ))}
          </ol>
          {/* After the rows, so it paints over a hovered or selected row's fill. */}
          {view === "graph" && (
            <HistoryGraph graph={graph} geometry={geometry} selectedId={selected.id} />
          )}
        </div>
        <section
          aria-label={versionName(selected)}
          className="space-y-4 border-t border-border pt-4"
        >
          <div className="flex items-start justify-between gap-2">
            <h3 className="text-base font-semibold">{versionName(selected)}</h3>
            <VersionStateChip state={selected.is_active ? "active" : null} />
          </div>
          {selected.notes && (
            <p className="whitespace-pre-wrap text-sm text-muted-foreground">{selected.notes}</p>
          )}
          <VersionFacts version={selected} />
          {/* Only what this version can do now: a version without G-code has
              nothing to view, so no disabled button stands in for it. */}
          <div className="flex flex-wrap gap-2">
            {activatable ? (
              <Button type="button" onClick={() => onActivate(selected)}>
                <CircleCheck className="size-4" aria-hidden />
                {uiText("designVersions.activate", { version: versionTag(selected) })}
              </Button>
            ) : (
              selected.gcode_count > 0 && (
                <Button type="button" variant="outline" onClick={onViewGcode}>
                  <Layers className="size-4" aria-hidden />
                  {uiText("designVersions.viewGcode")}
                </Button>
              )
            )}
            {pair && compareTarget && (
              <Button
                type="button"
                variant="outline"
                onClick={() => onCompare(pair.reference, pair.compare)}
              >
                <GitCompareArrows className="size-4" aria-hidden />
                {uiText("designVersions.compareWith", { version: versionTag(compareTarget) })}
              </Button>
            )}
            {onRemove && removableVersion(selected, tips) && (
              <Button
                type="button"
                variant="danger"
                className="ms-auto"
                onClick={() => onRemove(selected)}
              >
                <Trash2 className="size-4" aria-hidden />
                {uiText("designVersions.remove", { version: versionTag(selected) })}
              </Button>
            )}
          </div>
        </section>
      </section>
    </Localized>
  );
}
