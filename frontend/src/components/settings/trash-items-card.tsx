import { useState } from "react";
import { Box, Clock, Folder, RotateCcw, Trash2 } from "lucide-react";
import { formatBytes, formatDate } from "@/components/settings/settings-format";
import { trashRowMeta, trashRowSelectLabel } from "@/components/settings/trash-format";
import type { TrashItems } from "@/components/settings/use-trash-items";
import { SettingsEmptyRow } from "@/components/settings-card";
import {
  SETTINGS_BUTTON as BTN_SECONDARY,
  SETTINGS_BUTTON_DANGER as BTN_DANGER,
} from "@/components/settings-controls";
import { Checkbox } from "@/components/ui/checkbox";
import { MultipartSet } from "@/components/ui/multipart-set";
import { useAuth } from "@/lib/auth-context";
import { formatNumber, parseApiInstant } from "@/lib/format";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { trashRowKey, type TrashRow } from "@/lib/queries/settings-trash";
import { cn } from "@/lib/utils";

function TrashExpiry({ expiresAt }: { expiresAt: string | null | undefined }) {
  useUiLocale();
  const [now] = useState(Date.now);
  const expiry = parseApiInstant(expiresAt);
  if (!expiry) return null;
  const days = Math.ceil((expiry.getTime() - now) / 86_400_000);
  return (
    <span
      className={cn(
        "mt-1.5 inline-flex h-5.5 items-center gap-1.5 rounded-full bg-foreground/10 px-2.5 text-xs font-medium",
        days <= 3 ? "text-destructive" : "text-foreground/80",
      )}
    >
      <Clock className="size-3" aria-hidden="true" />
      {days <= 0
        ? uiText("Expired")
        : days === 1
          ? uiText("1 day left")
          : uiText("{value1} days left", { value1: formatNumber(days) })}
    </span>
  );
}

function TrashSelectionBar({ trash }: { trash: TrashItems }) {
  const { t } = useI18n();
  const { items, busy, selection } = trash;
  return (
    <div
      role="group"
      aria-label={uiText("Trash selection")}
      className="flex flex-wrap items-center gap-3 border-b border-border bg-muted px-4 py-3 text-sm text-muted-foreground sm:px-5"
    >
      <span className="flex items-center gap-3 font-medium text-foreground">
        <Checkbox
          checked={selection.rows.length === items.length}
          onChange={selection.toggleAll}
          disabled={busy !== null}
          ariaLabel={uiText("trash.selectAll")}
        />
        {uiText("trash.selectAll")}
      </span>
      <span>
        {selection.rows.length > 0
          ? uiText("trash.selectedCount", {
              value1: String(selection.rows.length),
              count: selection.rows.length,
            })
          : uiText("trash.itemsCount", {
              value1: String(items.length),
              count: Number(items.length),
            })}
      </span>
      {selection.rows.length > 0 && (
        <span className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={selection.restore}
            disabled={busy !== null}
            className={BTN_SECONDARY}
          >
            <RotateCcw className="size-3.5" aria-hidden="true" />
            {uiText("Restore selected")}
          </button>
          <button
            type="button"
            onClick={selection.ask}
            disabled={busy !== null}
            className={BTN_DANGER}
          >
            <Trash2 className="size-3.5" aria-hidden="true" />
            {uiText("Delete selected")}
          </button>
        </span>
      )}
      {items.some((item) => item.kind === "model") && (
        <span className="ml-auto text-xs tabular-nums">
          {t("Known model storage: {size}", {
            size: formatBytes(
              items.reduce(
                (total, item) => total + (item.kind === "model" ? item.size_bytes : 0),
                0,
              ),
            ),
          })}
        </span>
      )}
    </div>
  );
}

function TrashItem({ item, trash }: { item: TrashRow; trash: TrashItems }) {
  useUiLocale();
  const { busy, selection } = trash;
  return (
    <div className="grid grid-cols-[auto_auto_minmax(0,1fr)] items-center gap-3 p-4 sm:p-5 lg:grid-cols-[auto_auto_minmax(0,1fr)_auto]">
      <Checkbox
        checked={selection.has(trashRowKey(item))}
        onChange={() => selection.toggle(trashRowKey(item))}
        disabled={busy !== null}
        ariaLabel={trashRowSelectLabel(item)}
      />
      <div
        aria-hidden
        className="flex size-12 items-center justify-center rounded-md border border-border bg-muted text-muted-foreground"
      >
        {item.kind === "collection" ? (
          <Folder className="h-5 w-5" />
        ) : item.kind === "multipart" ? (
          <MultipartSet className="h-5 w-5" />
        ) : (
          <Box className="h-5 w-5" />
        )}
      </div>
      <div className="min-w-0">
        <p className="settings-list-title break-words">{item.name}</p>
        <p className="settings-list-meta">
          {[
            ...trashRowMeta(item),
            item.expires_at
              ? uiText("Deleted {value1} · Expires {value2}", {
                  value1: String(formatDate(item.deleted_at)),
                  value2: String(formatDate(item.expires_at)),
                })
              : uiText("Deleted {value1} · No expiry", {
                  value1: String(formatDate(item.deleted_at)),
                }),
          ].join(" · ")}
        </p>
        <TrashExpiry expiresAt={item.expires_at} />
      </div>
      <div className="col-start-3 flex flex-wrap gap-2 lg:col-start-auto lg:justify-end">
        <button
          type="button"
          onClick={() => trash.restore(trashRowKey(item))}
          disabled={busy !== null}
          className={BTN_SECONDARY}
        >
          <RotateCcw className="size-3.5" aria-hidden="true" />
          {uiText("Restore")}
        </button>
        <button
          type="button"
          onClick={() => trash.purge.ask(trashRowKey(item))}
          disabled={busy !== null}
          className={BTN_DANGER}
        >
          <Trash2 className="size-3.5" aria-hidden="true" />
          {uiText("Delete")}
        </button>
      </div>
    </div>
  );
}

export function TrashItemsCard({ trash }: { trash: TrashItems }) {
  useUiLocale();
  const { user } = useAuth();
  const { read, items } = trash;
  return (
    <section
      aria-label={uiText("trash.itemsTitle")}
      className="overflow-hidden rounded-lg border border-border bg-card"
    >
      {items.length > 0 && <TrashSelectionBar trash={trash} />}
      <div className="divide-y divide-border">
        {!user ? (
          <p className="p-4 sm:p-5 text-sm text-muted-foreground">
            {uiText("Sign in to manage the trash.")}
          </p>
        ) : read.isFetching ? (
          <p className="p-4 sm:p-5 text-sm text-muted-foreground">{uiText("Loading...")}</p>
        ) : read.isError ? (
          <p role="alert" className="p-4 text-sm">
            {uiText("settings.trashLoadFailed")}
          </p>
        ) : items.length === 0 ? (
          <SettingsEmptyRow className="px-5">
            <strong className="font-medium text-foreground">{uiText("Trash is empty.")}</strong>{" "}
            {uiText("trash.emptyHelp")}
          </SettingsEmptyRow>
        ) : (
          items.map((item) => <TrashItem key={trashRowKey(item)} item={item} trash={trash} />)
        )}
      </div>
    </section>
  );
}
