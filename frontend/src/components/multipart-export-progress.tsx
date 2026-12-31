import { MultipartExportDownload } from "@/components/multipart-export-download";
import { Spinner } from "@/components/ui/spinner";
import { useExportTask } from "@/lib/use-export-task";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText, type MessageKey } from "@/lib/locale";
import { taskDetail } from "@/lib/task-center";
import type { LeftOutPieces, LeftOutReason } from "@/types/multipart-exports";

const REASONS = {
  unreadable: "multipart.export.reason.unreadable",
  too_detailed: "multipart.export.reason.tooDetailed",
  too_large: "multipart.export.tooLarge",
  no_room: "multipart.export.reason.noRoom",
} as const satisfies Record<LeftOutReason, MessageKey>;

function LeftOut({ pieces }: { pieces: readonly LeftOutPieces[] }) {
  return (
    <section>
      <h3 className="text-sm font-semibold">{uiText("multipart.export.leftOut")}</h3>
      <ul className="mt-1 divide-y divide-border">
        {pieces.map((piece, index) => (
          <li key={index} className="flex items-baseline justify-between gap-3 py-2 text-sm">
            <span className="flex min-w-0 gap-1">
              <span className="truncate" title={piece.part}>
                {piece.part}
              </span>
              <span className="shrink-0 tabular-nums text-muted-foreground">
                × {piece.quantity}
              </span>
            </span>
            <span className="shrink-0 text-muted-foreground">{uiText(REASONS[piece.reason])}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** An export from its request to its file. The task list shows the same Job. */
export function MultipartExportProgress({ jobId }: { jobId: string }) {
  useUiLocale();
  const task = useExportTask(jobId);
  if (task?.status === "completed" && task.multipartExport) {
    return (
      <div className="space-y-5">
        <div>
          <p role="status" className="text-sm font-medium">
            {taskDetail(task)}
          </p>
          {task.multipartExport.pieces && (
            <p className="text-sm tabular-nums">
              {uiText("multipart.export.placedOf", {
                placed: formatNumber(task.multipartExport.pieces.placed),
                requested: formatNumber(task.multipartExport.pieces.requested),
              })}
            </p>
          )}
          <p className="text-sm text-muted-foreground">{uiText("multipart.export.kept")}</p>
        </div>
        <MultipartExportDownload file={task.multipartExport} />
        {task.multipartExport.leftOut.length > 0 && (
          <LeftOut pieces={task.multipartExport.leftOut} />
        )}
      </div>
    );
  }
  if (task?.status === "failed") {
    return (
      <p role="alert" className="text-sm text-destructive">
        {taskDetail(task)}
      </p>
    );
  }
  return (
    <div className="space-y-1">
      <p role="status" className="flex items-center gap-2 text-sm font-medium">
        <Spinner />
        {task?.jobState ? taskDetail(task) : uiText("Waiting to start")}
      </p>
      <p className="text-sm text-muted-foreground">{uiText("multipart.export.safeToClose")}</p>
    </div>
  );
}
