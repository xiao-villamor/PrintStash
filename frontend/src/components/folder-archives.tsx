import { Download, FileArchive } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useFolderArchives } from "@/features/library/source-archives";
import { downloadSourceArchive } from "@/lib/api/source-archives";
import { userMessage } from "@/lib/errors";
import { formatBytes } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { SourceArchive } from "@/types";

/** The archive files Library sources hold in the open folder (`null`: the
 *  root), each downloadable from its source. Renders nothing when the folder
 *  holds none, so a library without listed archives looks as it always has. */
export function FolderArchives({ collectionId }: { collectionId: number | null }) {
  useUiLocale();
  const { archives, total, hasMore, loadingMore, loadMore } = useFolderArchives(collectionId, true);
  const [downloading, setDownloading] = useState<number | null>(null);
  if (archives === null || archives.length === 0) return null;

  async function download(archive: SourceArchive) {
    if (downloading !== null) return;
    setDownloading(archive.id);
    try {
      await downloadSourceArchive(archive);
    } catch (error) {
      toast.error(userMessage(error));
    } finally {
      setDownloading(null);
    }
  }

  return (
    <section className="folder-archives mx-4 mt-3 sm:mx-6" aria-label={uiText("Archives")}>
      <h2 className="flex items-baseline gap-2 pb-1 text-xs font-medium text-muted-foreground">
        {uiText("Archives")}
        <span className="font-mono">{total}</span>
      </h2>
      <ul className="divide-y divide-border border-y border-border">
        {archives.map((archive) => (
          <li key={archive.id} className="flex items-center gap-3 py-1.5">
            <FileArchive className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm" title={archive.name}>
                {archive.name}
              </p>
              <p className="truncate font-mono text-2xs text-muted-foreground">
                {[
                  archive.format.toUpperCase(),
                  formatBytes(archive.size_bytes),
                  archive.library_name,
                ].join(" · ")}
              </p>
            </div>
            <Button
              variant="ghost"
              size="xs"
              loading={downloading === archive.id}
              disabled={downloading !== null && downloading !== archive.id}
              aria-label={uiText("Download {value1}", { value1: archive.name })}
              onClick={() => void download(archive)}
            >
              <Download className="h-3.5 w-3.5" aria-hidden />
              {uiText("Download")}
            </Button>
          </li>
        ))}
      </ul>
      {hasMore && (
        <Button variant="ghost" size="xs" className="mt-1" loading={loadingMore} onClick={loadMore}>
          {uiText("Show more archives")}
        </Button>
      )}
    </section>
  );
}
