import type { ReactNode } from "react";

import { Reading } from "@/components/statistics/figure";
import { Link } from "@/lib/link";
import { barFraction } from "@/lib/statistics-readings";
import { cn } from "@/lib/utils";

/**
 * A ranked row's name on a band as long as its share of the scale, so the
 * list reads as one shape: the band deepens towards its end,
 * and a group without a name draws in the quiet neutral. The band is
 * positioned out of flow, so a changing reading never reflows the name.
 */
export function RankBand({
  fraction,
  muted = false,
  children,
}: {
  fraction: number | null;
  muted?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="relative isolate min-w-0">
      <span
        aria-hidden
        className={cn(
          "absolute inset-y-0 start-0 -z-10 rounded-md",
          muted ? "bg-muted" : "bg-chart-blue-band",
        )}
        style={{ width: `${barFraction(fraction) * 100}%` }}
      />
      {children}
    </div>
  );
}

export interface RankedItem {
  key: string;
  label: string;
  /** A quieter second part of the name, such as a brand or a printer. */
  detail?: string | null;
  /** What the bar measures, against the list's scale. */
  value: number | null;
  shown: string;
  href?: string | null;
  /** The group has no name to show, such as a material nobody recorded. */
  unknown?: boolean;
  /** A line under the bar, such as where a failure cause comes from. */
  note?: ReactNode;
}

/**
 * A ranked list: each row names its group on a band measured against the
 * list's scale, with the reading at the end. The leader's rank reads
 * strongest, and groups without a name sit quietly at the bottom.
 */
export function RankingList({
  items,
  label,
  scale,
  links = true,
}: {
  items: readonly RankedItem[];
  label: string;
  /** The bar's full length; the largest reading when omitted. */
  scale?: number;
  /** A preview inside "Add panels" names rows without linking away. */
  links?: boolean;
}) {
  const full = scale ?? Math.max(0, ...items.map((item) => item.value ?? 0));
  return (
    <ol aria-label={label} className="flex flex-col gap-1.5">
      {items.map((item, index) => (
        <li
          key={item.key}
          className="grid grid-cols-[1.25rem_minmax(0,1fr)_auto] items-center gap-x-3 text-sm"
        >
          <span
            className={cn(
              "font-mono text-xs tabular-nums",
              index === 0 && !item.unknown
                ? "font-semibold text-foreground"
                : "text-muted-foreground",
            )}
          >
            {index + 1}
          </span>
          <RankBand
            fraction={item.value === null || full <= 0 ? null : item.value / full}
            muted={item.unknown}
          >
            <span
              className={cn(
                "block truncate px-2.5 py-1.5",
                item.unknown && "text-muted-foreground",
              )}
              title={item.detail ? `${item.label} · ${item.detail}` : item.label}
            >
              {links && item.href ? (
                <Link href={item.href} className="hover:underline">
                  {item.label}
                </Link>
              ) : (
                item.label
              )}
              {item.detail && (
                <span className="text-xs text-muted-foreground"> · {item.detail}</span>
              )}
            </span>
          </RankBand>
          <Reading shown={item.shown} size="sm" />
          {item.note && (
            <span className="col-start-2 col-end-4 px-2.5 pb-1 text-xs text-muted-foreground">
              {item.note}
            </span>
          )}
        </li>
      ))}
    </ol>
  );
}
