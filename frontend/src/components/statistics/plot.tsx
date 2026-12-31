import { useChartEntrance } from "@/lib/use-chart-entrance";
import { useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

import type { PlotFrame, PlotTarget } from "@/components/statistics/plot-frame";
import { useFrame } from "@/components/statistics/use-plot-frame";
import {
  CHART_BAR_CURSOR,
  CHART_COLUMN_GAP,
  CHART_COLUMN_MAX,
  CHART_GRID,
  CHART_LINE_CURSOR,
  CHART_REFERENCE,
  CHART_TICK,
  chartId,
} from "@/lib/chart-style";
import { cn } from "@/lib/utils";

function useSize() {
  const box = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return;
    const measure = () => {
      const { clientWidth: width, clientHeight: height } = element;
      setSize((current) =>
        current.width === width && current.height === height ? current : { width, height },
      );
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [box, size] as const;
}

export interface Drawing {
  frame: PlotFrame;
  x: (at: number) => number;
  y: (value: number) => number;
  base: number;
  crown: number;
  column: number;
  right: number;
  hovered: number | null;
}

const CROWN_PX = 24;
const FOOT_PX = 28;
const COLUMN_SHARE = 1 - (2 * parseFloat(CHART_COLUMN_GAP)) / 100;
const CARD_GAP_PX = 14;
const CARD_PX = 260;

interface PlotProps {
  label: string;
  target: (room: number) => PlotTarget;
  tooltip: (at: number) => ReactNode;
  children: (drawing: Drawing) => ReactNode;
  above?: (drawing: Drawing) => ReactNode;
}

/** A plot that takes its box's width and height. */
export function Plot({
  height,
  minHeight,
  ...props
}: PlotProps & {
  height: number | "fill";
  minHeight: number;
}) {
  const [box, size] = useSize();
  return (
    <div
      ref={box}
      className={cn("relative min-w-0", height === "fill" && "flex-1")}
      style={height === "fill" ? { minHeight } : { height }}
    >
      {size.width > 0 && size.height > 0 && <Canvas {...props} {...size} />}
    </div>
  );
}

function Axes({ drawing, height }: { drawing: Drawing; height: number }) {
  const { frame, right, x, y } = drawing;
  return (
    <>
      {frame.valueTicks.map((tick) => (
        <g key={tick.at} opacity={tick.opacity}>
          <line
            x1={frame.gutter}
            x2={right}
            y1={y(tick.at)}
            y2={y(tick.at)}
            stroke={CHART_GRID.stroke}
            strokeDasharray={tick.at === 0 ? undefined : CHART_GRID.strokeDasharray}
          />
          <text x={frame.gutter - 10} y={y(tick.at) + 4} textAnchor="end" {...CHART_TICK}>
            {tick.label}
          </text>
        </g>
      ))}
      {frame.bucketTicks.map((tick) => {
        const px = x(tick.at);
        const inside = Math.min(px - frame.gutter, right - px);
        return (
          <text
            key={tick.at}
            x={px}
            y={height - 6}
            textAnchor="middle"
            {...CHART_TICK}
            opacity={tick.opacity * Math.min(1, Math.max(0, 1 + (inside + 1) / 16))}
          >
            {tick.label}
          </text>
        );
      })}
    </>
  );
}

function Canvas({
  label,
  target: targetFor,
  tooltip,
  children,
  above,
  width,
  height,
}: PlotProps & { width: number; height: number }) {
  const clip = chartId("plot", useId());
  const right = 32;
  const target = useMemo(() => targetFor(width - right), [targetFor, width]);
  const frame = useFrame(target, width);
  const marks = useChartEntrance(target.columns ? "chart-rise" : "chart-draw");
  const notes = useChartEntrance("chart-note");
  const [hover, setHover] = useState<number | null>(null);
  const room = Math.max(1, width - right - frame.gutter);
  const base = height - FOOT_PX;
  const x = (at: number) => frame.gutter + ((at - frame.start) / (frame.end - frame.start)) * room;
  const y = (value: number) => base - (value / frame.top) * (base - CROWN_PX);
  const index = hover === null ? -1 : target.points.findIndex((point) => point.at === hover);
  const hovered = index < 0 ? null : hover;
  const bucket = (frame.span / (frame.end - frame.start)) * room;
  const drawing: Drawing = {
    frame,
    x,
    y,
    base,
    crown: CROWN_PX,
    column: Math.max(1, Math.min(CHART_COLUMN_MAX, bucket * COLUMN_SHARE)),
    right: width - right,
    hovered,
  };
  const at = hovered === null ? 0 : x(hovered);
  const flipped = at > width - CARD_PX;
  const step = (offset: number) => {
    const last = target.points.length - 1;
    const next = Math.min(last, Math.max(0, (index < 0 ? last + 1 : index) + offset));
    setHover(target.points[next]?.at ?? null);
  };
  return (
    <>
      <svg
        width={width}
        height={height}
        role="application"
        tabIndex={0}
        aria-label={label}
        className="absolute inset-0 block rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring"
        onPointerMove={(event) => {
          const left = event.currentTarget.getBoundingClientRect().left;
          const day =
            frame.start +
            ((event.clientX - left - frame.gutter) / room) * (frame.end - frame.start);
          const nearest = target.points.reduce<number | null>(
            (best, point) =>
              best === null || Math.abs(point.at - day) < Math.abs(best - day) ? point.at : best,
            null,
          );
          setHover(nearest);
        }}
        onPointerLeave={() => setHover(null)}
        onBlur={() => setHover(null)}
        onKeyDown={(event) => {
          if (event.key === "ArrowLeft") step(-1);
          else if (event.key === "ArrowRight") step(1);
          else if (event.key === "Escape" && hovered !== null) setHover(null);
          else return;
          event.preventDefault();
          event.stopPropagation();
        }}
      >
        <clipPath id={clip}>
          <rect x={frame.gutter - 2} y={0} width={room + 4} height={height} />
        </clipPath>
        <Axes drawing={drawing} height={height} />
        {hovered !== null && (
          <g
            className="transition-transform duration-press ease-out motion-reduce:transition-none"
            style={{ transform: `translateX(${at}px)` }}
          >
            {frame.columns ? (
              <rect
                x={-bucket / 2}
                width={bucket}
                y={CROWN_PX - 8}
                height={base - CROWN_PX + 8}
                rx={4}
                {...CHART_BAR_CURSOR}
              />
            ) : (
              <line y1={CROWN_PX - 8} y2={base} {...CHART_LINE_CURSOR} />
            )}
          </g>
        )}
        <g clipPath={`url(#${clip})`}>
          <g {...marks}>{children(drawing)}</g>
          {frame.level !== null && (
            <line
              x1={frame.gutter}
              x2={width - right}
              y1={y(frame.level)}
              y2={y(frame.level)}
              {...CHART_REFERENCE}
              {...notes}
            />
          )}
        </g>
        {above && <g {...notes}>{above(drawing)}</g>}
      </svg>
      {hovered !== null && (
        <div
          aria-live="polite"
          className="pointer-events-none absolute top-1 left-0 z-10 transition-transform duration-press ease-out motion-reduce:transition-none"
          style={{
            transform: flipped
              ? `translateX(max(0px, calc(${at - CARD_GAP_PX}px - 100%)))`
              : `translateX(${at + CARD_GAP_PX}px)`,
          }}
        >
          {tooltip(hovered)}
        </div>
      )}
    </>
  );
}

/** A reading printed over its mark, kept inside the plot at both ends. */
export function MarkLabel({
  drawing,
  at,
  y,
  children,
}: {
  drawing: Drawing;
  at: number;
  y: number;
  children: string;
}) {
  const half = children.length * 3.7;
  const x = drawing.x(at);
  if (x < drawing.frame.gutter - 2 || x > drawing.right + 2) return null;
  return (
    <text
      x={Math.min(drawing.right + 28 - half, Math.max(drawing.frame.gutter + half, x))}
      y={y}
      textAnchor="middle"
      {...CHART_TICK}
      fontWeight={600}
      fill="var(--foreground)"
    >
      {children}
    </text>
  );
}
