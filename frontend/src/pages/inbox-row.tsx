import { memo } from "react";
import { CheckCircle2, CircleAlert, Clock3, FileCheck2, RefreshCw, Trash2 } from "lucide-react";

import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import type { retryPendingImport } from "@/lib/api";
import { getErrorMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { InboxItem } from "@/types";
import { inboxCanImport, inboxFiles, inboxProviderLabel, inboxResultPath } from "./inbox-summary";

const deferredRowStyle = {
  contentVisibility: "auto",
  containIntrinsicBlockSize: "auto 3rem",
} as const;

/** One Pending Import. Typing or selecting elsewhere on the page must not redraw it. */
export const ImportRow = memo(function ImportRow({
  item,
  deferRendering,
  age,
  retry,
  deleting,
  onDelete,
  selected,
  onSelect,
  onImport,
}: {
  item: InboxItem;
  deferRendering: boolean;
  age: string;
  retry: typeof retryPendingImport;
  deleting: boolean;
  onDelete: (item: InboxItem) => void;
  selected: boolean;
  onSelect: (id: number) => void;
  onImport: (ids: number[]) => void;
}) {
  const { locale, t } = useI18n();
  const title = capturedTitle(item) || item.source_hostname || t("inbox.pendingImport");
  const provider = inboxProviderLabel(item) || t("inbox.sourcePreparing");
  const fileCount = inboxFiles(item).length;
  return (
    <li
      className="flex min-w-0 flex-wrap items-center justify-between gap-3 px-5 py-4"
      style={deferRendering ? deferredRowStyle : undefined}
    >
      <div className="flex min-w-0 flex-1 basis-64 items-start gap-3">
        {inboxCanImport(item) && (
          <div className="pt-1">
            <Checkbox
              checked={selected}
              onChange={() => onSelect(item.id)}
              ariaLabel={t("inbox.selectFile", { name: title })}
            />
          </div>
        )}
        {item.thumbnail_url && (
          <ProtectedThumbnail
            path={item.thumbnail_url}
            alt=""
            placeholder={null}
            className="size-12 shrink-0 overflow-hidden rounded-md bg-muted"
            imageClassName="size-full object-cover"
          />
        )}
        <span className="sr-only">
          <StateIcon item={item} />
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="line-clamp-2 break-words text-sm font-medium leading-5 text-foreground">
            {title}
          </h3>
          {item.data_unreadable && item.error_code !== "pending_import_data_unreadable" && (
            <p className="mt-1 text-sm text-destructive">
              {getErrorMessage("pending_import_data_unreadable")}
            </p>
          )}
          {item.state === "failed" && (
            <>
              {item.error_code && (
                <p className="mt-1 text-sm text-destructive">{getErrorMessage(item.error_code)}</p>
              )}
              {item.source_url && (
                <p className="mt-1 break-all text-sm text-muted-foreground">{item.source_url}</p>
              )}
            </>
          )}
          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span className="text-muted-foreground">{provider}</span>
            <span className="inline-flex items-center gap-1">
              ·{" "}
              <time
                dateTime={item.completed_at || item.created_at}
                title={new Date(item.completed_at || item.created_at).toLocaleString(locale)}
              >
                {age}
              </time>
            </span>
            {fileCount > 0 && (
              <span className="inline-flex items-center gap-1">
                · {t("inbox.fileSummary", { count: String(fileCount) })}
              </span>
            )}
            {item.results.length > 0 && (
              <span>{t("inbox.resultSummary", { count: String(item.results.length) })}</span>
            )}
            <Badge variant={statusVariant(item)}>{statusLabel(item, t)}</Badge>
          </div>
        </div>
      </div>
      <ImportActions
        item={item}
        retry={retry}
        deleting={deleting}
        onDelete={onDelete}
        onImport={onImport}
      />
    </li>
  );
});

function ImportActions({
  item,
  retry,
  deleting,
  onDelete,
  onImport,
}: {
  item: InboxItem;
  retry: typeof retryPendingImport;
  deleting: boolean;
  onDelete: (item: InboxItem) => void;
  onImport: (ids: number[]) => void;
}) {
  const { t } = useI18n();
  const resultPath = inboxResultPath(item);
  return (
    <div className="flex min-w-0 shrink-0 items-center justify-between gap-3 border-t border-border pt-3 sm:justify-end sm:border-0 sm:pt-0">
      <div className="flex flex-wrap justify-end gap-2">
        {inboxCanImport(item) && (
          <Button size="xs" variant="outline" onClick={() => onImport([item.id])}>
            {t("inbox.import")}
          </Button>
        )}
        {item.state === "failed" && item.retryable && (
          <Button
            size="xs"
            variant="outline"
            onClick={() => {
              const session = getSessionVersion();
              void retry(item.id)
                .then(() => {
                  if (getSessionVersion() === session) toast.success(t("inbox.retryQueued"));
                })
                .catch((error) => {
                  if (getSessionVersion() === session) toast.error(error);
                });
            }}
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden />
            {t("inbox.retry")}
          </Button>
        )}
        {resultPath &&
        item.completion !== "partial" &&
        (item.results.length <= 1 || item.resulting_multipart_model_id !== null) ? (
          <Button size="xs" variant="outline" asChild>
            <Link href={resultPath}>
              {item.resulting_multipart_model_id === null
                ? t("inbox.openModel")
                : t("inbox.openMultipart")}
            </Link>
          </Button>
        ) : (
          <Button size="xs" variant="outline" asChild>
            <Link href={`/inbox/${item.id}`}>
              {item.state === "review" ? t("inbox.review") : t("inbox.view")}
            </Link>
          </Button>
        )}
        {item.state !== "importing" && item.state !== "resolving" && (
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            aria-label={t("inbox.delete")}
            title={t("inbox.delete")}
            loading={deleting}
            onClick={() => onDelete(item)}
          >
            <Trash2 className="h-3.5 w-3.5 text-muted-foreground" aria-hidden />
          </Button>
        )}
      </div>
    </div>
  );
}

function capturedTitle(item: InboxItem): string | null {
  if (item.manifest.schema_version === 2) {
    const title = item.manifest.source.fields.title?.value.trim();
    if (title) return title;
  }
  return item.display_title?.trim() || null;
}

function StateIcon({ item }: { item: InboxItem }) {
  if (item.state === "completed")
    return <CheckCircle2 className="h-4 w-4 text-success" aria-hidden="true" />;
  if (item.state === "failed")
    return <CircleAlert className="h-4 w-4 text-destructive" aria-hidden="true" />;
  if (item.state === "review")
    return <FileCheck2 className="h-4 w-4 text-primary" aria-hidden="true" />;
  return <Clock3 className="h-4 w-4 text-muted-foreground" aria-hidden="true" />;
}

function statusVariant(item: InboxItem): "destructive" | "success" | "warning" | "secondary" {
  if (item.state === "failed") return "destructive";
  if (item.state === "completed") return "success";
  if (item.state === "review") return "warning";
  return "secondary";
}

function statusLabel(item: InboxItem, t: ReturnType<typeof useI18n>["t"]): string {
  if (item.completion === "partial") return t("inbox.partial");
  if (item.state === "review") return t("inbox.needsReview");
  if (item.state === "completed") return t("inbox.completed");
  switch (item.state) {
    case "captured":
      return t("inbox.state.captured");
    case "resolving":
      return t("inbox.state.resolving");
    case "importing":
      return t("inbox.state.importing");
    case "failed":
      return t("inbox.state.failed");
    default:
      return item.state;
  }
}
