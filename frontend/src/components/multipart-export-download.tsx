import { useState } from "react";
import { Download } from "lucide-react";

import { Button } from "@/components/ui/button";
import { downloadMultipartExport } from "@/lib/api/multipart-exports";
import { formatBytes } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { MultipartExportFile } from "@/lib/task-center";
import { toast } from "@/lib/toast";

/** The file of a finished export, wherever its Job is shown. */
export function MultipartExportDownload({ file }: { file: MultipartExportFile }) {
  useUiLocale();
  const [saving, setSaving] = useState(false);

  async function save() {
    setSaving(true);
    try {
      await downloadMultipartExport(file.id, file.filename);
    } catch (cause) {
      toast.error(cause);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex items-center justify-between gap-3 py-2">
      <div className="min-w-0">
        <p className="truncate text-sm" title={file.filename}>
          {file.filename}
        </p>
        <p className="text-xs tabular-nums text-muted-foreground">{formatBytes(file.sizeBytes)}</p>
      </div>
      <Button
        type="button"
        variant="outline"
        size="sm"
        loading={saving}
        aria-label={uiText("multipart.export.download", { file: file.filename })}
        onClick={() => void save()}
      >
        {!saving && <Download className="h-4 w-4" aria-hidden />}
        {uiText("Download")}
      </Button>
    </div>
  );
}
