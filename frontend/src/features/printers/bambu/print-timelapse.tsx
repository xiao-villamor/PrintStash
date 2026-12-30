import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Film, Download } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Modal } from "@/components/ui/modal";
import { ErrorState } from "@/components/ui/error-state";
import {
  downloadCardFile,
  listCardFolder,
  printRecording,
  CARD_LISTING_LIMIT,
} from "@/lib/api/printer-card";
import { formatBytes } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { CardFileRead } from "@/types/printers";
import { useBambuText, type BambuText } from "./text";

type Attempt = { printerId: number; jobId: number; filename: string; date: React.ReactNode };

export function PrintTimelapse(props: Attempt) {
  const [open, setOpen] = useState(false);
  const t = useBambuText();
  if (!t) return null;
  return (
    <>
      <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
        <Film className="size-4" aria-hidden />
        {t("video.title")}
      </Button>
      {open && (
        <Modal open onClose={() => setOpen(false)} title={t("video.title")} className="sm:max-w-xl">
          <RecordingPicker {...props} t={t} />
        </Modal>
      )}
    </>
  );
}

function RecordingPicker({ printerId, jobId, filename, date, t }: Attempt & { t: BambuText }) {
  const client = useQueryClient();
  const api = printRecording(printerId, jobId);
  const key = ["printers", printerId, "timelapse", jobId] as const;
  const [confirm, setConfirm] = useState(false);
  const saved = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => api.read(signal),
    refetchInterval: (query) => (query.state.data?.state === "saving" ? 2000 : false),
    staleTime: 0,
  });
  const files = useQuery({
    queryKey: ["printers", printerId, "card", "timelapse"],
    queryFn: ({ signal }) => listCardFolder(printerId, "timelapse", { signal }),
    enabled: saved.isSuccess && saved.data === null,
    staleTime: 0,
  });
  const change = useMutation({
    mutationFn: async (value: { file: CardFileRead } | { token: string }) => {
      if ("token" in value) {
        await api.remove(value.token);
        return null;
      }
      return api.save(value.file);
    },
    onSuccess: async (video) => {
      await client.cancelQueries({ queryKey: key });
      client.setQueryData(key, video);
      setConfirm(false);
    },
    onError: () => {
      toast.error(t("video.error"));
      void saved.refetch();
    },
  });
  const download = useMutation({
    mutationFn: (file: CardFileRead) => downloadCardFile(printerId, "timelapse", file.name),
    onError: (error) => toast.error(error),
  });
  const video = saved.data;
  return (
    <div className="space-y-4 text-sm">
      <div>
        <p className="font-medium wrap-anywhere">{filename}</p>
        <p className="text-xs text-muted-foreground">
          #{jobId} · {date}
        </p>
      </div>
      {saved.isError ? (
        <ErrorState message={t("video.error")} onRetry={() => void saved.refetch()} />
      ) : saved.isPending ? (
        <p role="status">{uiText("Loading…")}</p>
      ) : video ? (
        <div className="space-y-3">
          <p className="wrap-anywhere">{video.name}</p>
          {video.state === "saving" ? (
            <p role="status">{t("video.saving")}</p>
          ) : video.state === "failed" ? (
            <>
              <p role="alert">{t("video.error")}</p>
              <Button
                size="sm"
                disabled={change.isPending}
                onClick={() => change.mutate({ token: video.token })}
              >
                {t("video.choose")}
              </Button>
            </>
          ) : (
            <>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  onClick={() => void api.download(video).catch((error) => toast.error(error))}
                >
                  {uiText("Download")}
                </Button>
                <Button size="sm" variant="outline" onClick={() => setConfirm(true)}>
                  {t("video.remove")}
                </Button>
              </div>
              <ConfirmModal
                open={confirm}
                onClose={() => setConfirm(false)}
                onConfirm={() => change.mutate({ token: video.token })}
                busy={change.isPending}
                title={t("video.remove")}
                description={t("video.confirm")}
              />
            </>
          )}
        </div>
      ) : (
        <>
          <p className="text-muted-foreground">{t("video.hint")}</p>
          {files.isError ? (
            <ErrorState message={t("card.unreadable")} onRetry={() => void files.refetch()} />
          ) : files.isPending ? (
            <p role="status">{t("card.reading")}</p>
          ) : files.data.length === 0 ? (
            <p>{t("card.empty")}</p>
          ) : (
            <ul className="max-h-80 divide-y overflow-y-auto">
              {files.data.map((file) => (
                <li key={file.name} className="flex items-center gap-2 py-2">
                  <div className="min-w-0 flex-1">
                    <p className="wrap-anywhere">{file.name}</p>
                    <p className="text-xs text-muted-foreground">{formatBytes(file.size_bytes)}</p>
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={t("card.download", { name: file.name })}
                    disabled={download.isPending}
                    onClick={() => download.mutate(file)}
                  >
                    <Download className="size-4" aria-hidden />
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={
                      files.isFetching ||
                      change.isPending ||
                      file.size_bytes <= 0 ||
                      file.size_bytes > 512 * 1024 * 1024
                    }
                    onClick={() => change.mutate({ file })}
                  >
                    {t("video.save")}
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {files.data?.length === CARD_LISTING_LIMIT && (
            <p>{t("card.more", { count: CARD_LISTING_LIMIT })}</p>
          )}
        </>
      )}
    </div>
  );
}
