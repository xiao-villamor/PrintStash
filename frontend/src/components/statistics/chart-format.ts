import { currentLocale } from "@/lib/locale";

export type BucketStyle = "short" | "long";

/** Mono 11px axis labels, shared by every Statistics chart. */
export const CHART_TICK = {
  className: "font-mono",
  fontSize: 11,
  fill: "var(--muted-foreground)",
};

export function dayLabel(day: string, style: BucketStyle) {
  return new Intl.DateTimeFormat(currentLocale(), {
    month: "short",
    day: "numeric",
    ...(style === "long" && { weekday: "short" }),
  }).format(new Date(`${day}T00:00:00`));
}
