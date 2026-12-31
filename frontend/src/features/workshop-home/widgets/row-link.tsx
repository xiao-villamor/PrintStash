import { ChevronRight, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { Skeleton } from "@/components/ui/skeleton";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { currentLocale } from "@/lib/locale";
import { parseApiInstant } from "@/lib/format";

function time(value: string) {
  const instant = parseApiInstant(value);
  return instant ? (
    <time dateTime={instant.toISOString()}>
      {new Intl.DateTimeFormat(currentLocale(), { dateStyle: "short", timeStyle: "short" }).format(
        instant,
      )}
    </time>
  ) : null;
}

/** One linked row of a Home list: what it is, why it is here, and when. */
export function RowLink({
  href,
  title,
  caption,
  timestamp,
  thumbnail,
  attention = false,
}: {
  href: string;
  title: string;
  caption?: string;
  timestamp?: string;
  thumbnail?: ReactNode;
  attention?: boolean;
}) {
  return (
    <Link
      href={href}
      className="group flex min-h-12 items-center gap-3 px-4 py-2 text-sm hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
    >
      {attention && <TriangleAlert aria-hidden className="size-4 shrink-0 text-warning" />}
      {thumbnail}
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium text-foreground">{title}</span>
        {caption && <span className="block text-xs text-muted-foreground">{caption}</span>}
      </span>
      {timestamp && (
        <span className="hidden text-xs text-muted-foreground sm:inline">{time(timestamp)}</span>
      )}
      <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
    </Link>
  );
}

/** A row that needs a look but has no screen of its own to open. */
export function AttentionRow({ title, caption }: { title: string; caption: string }) {
  return (
    <div className="flex items-center gap-3 px-4 py-2 text-sm">
      <TriangleAlert aria-hidden className="size-4 shrink-0 text-warning" />
      <div className="min-w-0">
        <p>{title}</p>
        <p className="text-xs text-muted-foreground">{caption}</p>
      </div>
    </div>
  );
}

/** A widget's body while its first read is out: a few quiet lines, never a layout shift. */
export function WidgetLoading() {
  const { t } = useI18n();
  return (
    <div role="status" aria-label={t("Loading…")} className="grid gap-2 p-4">
      <Skeleton className="h-4 w-3/4" />
      <Skeleton className="h-4 w-1/2" />
      <Skeleton className="h-4 w-2/3" />
    </div>
  );
}
