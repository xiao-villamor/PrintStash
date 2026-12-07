import { currentLocale, uiText } from "@/lib/locale";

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

/** Labels for calendar buckets: a day, the week starting on a day, or a month. */
export function bucketFormatter(step: "day" | "week" | "month") {
  return (bucket: string, style: BucketStyle) => {
    const date = new Date(`${bucket}T00:00:00`);
    if (step === "month") {
      return new Intl.DateTimeFormat(currentLocale(), {
        month: style === "long" ? "long" : "short",
        year: style === "long" ? "numeric" : "2-digit",
      }).format(date);
    }
    const day = new Intl.DateTimeFormat(currentLocale(), {
      month: "short",
      day: "numeric",
      ...(style === "long" && step === "day" && { weekday: "short", year: "numeric" }),
    }).format(date);
    return step === "week" && style === "long" ? uiText("stats.weekOf", { date: day }) : day;
  };
}
