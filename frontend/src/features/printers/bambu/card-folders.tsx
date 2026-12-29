import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Trash2 } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import {
  CARD_LISTING_LIMIT,
  deleteCardFile,
  downloadCardFile,
  listCardFolder,
} from "@/lib/api/printer-card";
import { parseApiError, userMessage } from "@/lib/errors";
import { formatBytes } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { CardFileRead, CardFolder } from "@/types/printers";
import { useBambuText, type BambuText } from "./text";

const FOLDERS: readonly CardFolder[] = ["timelapse", "models", "root"];

function cardProblem(cause: unknown, t: BambuText) {
  return parseApiError(cause).code.startsWith("bambu_ftps_")
    ? t("card.unreadable")
    : userMessage(cause);
}

/**
 * The folders of the memory card besides the print cache. Each read opens a connection
 * to the printer, so a folder is read when someone opens it and never in the background.
 */
export default function CardFolders({
  printerId,
  deletionBlockReason,
}: {
  printerId: number;
  deletionBlockReason: string | null;
}) {
  const t = useBambuText();
  const id = useId();
  const client = useQueryClient();
  const [folder, setFolder] = useState<CardFolder | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<CardFileRead | null>(null);
  const queryKey = ["printers", printerId, "card", folder] as const;
  const listing = useQuery({
    queryKey,
    queryFn: ({ signal }) => listCardFolder(printerId, folder!, { signal }),
    enabled: folder !== null,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  if (!t) return null;
  const text = t;

  async function change(name: string, action: () => Promise<void>) {
    setBusy(name);
    try {
      await action();
    } catch (cause) {
      toast.error(cardProblem(cause, text));
    } finally {
      setBusy(null);
    }
  }

  async function confirmDelete(open: CardFolder, file: CardFileRead) {
    await change(file.name, async () => {
      try {
        await deleteCardFile(printerId, open, file);
        toast.success(uiText("Printer file deleted"));
      } finally {
        setDeleting(null);
        await client.invalidateQueries({ queryKey, exact: true });
      }
    });
  }

  return (
    <section className="printer-explorer" aria-labelledby={id}>
      <div className="printer-explorer-header">
        <h2 id={id} className="text-sm font-semibold">
          {t("card.title")}
        </h2>
        <p className="text-xs text-muted-foreground">{t("card.hint")}</p>
      </div>
      <div className="printer-explorer-toolbar" role="group" aria-label={t("card.folders")}>
        {FOLDERS.map((name) => (
          <Button
            key={name}
            size="sm"
            variant={name === folder ? "secondary" : "outline"}
            aria-pressed={name === folder}
            onClick={() => setFolder(name)}
          >
            {t(`card.${name}`)}
          </Button>
        ))}
      </div>
      {deletionBlockReason && (
        <p className="border-b border-border px-4 py-2 text-xs last:border-b-0 text-muted-foreground">
          {deletionBlockReason}
        </p>
      )}
      {folder && listing.isPending && (
        <p role="status" className="p-4 text-sm text-muted-foreground">
          {t("card.reading")}
        </p>
      )}
      {folder && listing.isError && (
        <div className="p-4">
          <ErrorState
            message={cardProblem(listing.error, t)}
            onRetry={() => void listing.refetch()}
            retrying={listing.isFetching}
          />
        </div>
      )}
      {folder && listing.isSuccess && listing.data.length === 0 && (
        <div className="space-y-1 p-4 text-sm">
          <p>{t("card.empty")}</p>
          <p className="text-xs text-muted-foreground">{t("card.internal")}</p>
        </div>
      )}
      {folder && listing.isSuccess && listing.data.length > 0 && (
        <ul className="divide-y divide-border">
          {listing.data.map((file) => (
            <li key={file.name} className="flex items-center gap-3 px-4 py-2 text-sm">
              <span className="min-w-0 flex-1 wrap-anywhere">{file.name}</span>
              <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                {formatBytes(file.size_bytes)}
              </span>
              <Button
                size="sm"
                variant="ghost"
                aria-label={t("card.download", { name: file.name })}
                title={uiText("Download")}
                loading={busy === file.name && deleting === null}
                disabled={busy !== null}
                onClick={() =>
                  void change(file.name, () => downloadCardFile(printerId, folder, file.name))
                }
              >
                <Download className="size-4" aria-hidden="true" />
              </Button>
              <Button
                size="sm"
                variant="ghost"
                aria-label={t("card.delete", { name: file.name })}
                title={deletionBlockReason ?? uiText("Delete")}
                disabled={busy !== null || deletionBlockReason !== null}
                onClick={() => setDeleting(file)}
              >
                <Trash2 className="size-4" aria-hidden="true" />
              </Button>
            </li>
          ))}
        </ul>
      )}
      {folder && listing.isSuccess && listing.data.length >= CARD_LISTING_LIMIT && (
        <p className="border-t border-border px-4 py-2 text-xs text-muted-foreground">
          {t("card.more", { count: CARD_LISTING_LIMIT })}
        </p>
      )}
      <ConfirmModal
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={() => {
          if (deleting && folder) void confirmDelete(folder, deleting);
        }}
        busy={busy !== null}
        title={t("card.deleteTitle")}
        description={deleting ? t("card.deleteBody", { name: deleting.name }) : ""}
      />
    </section>
  );
}
