import { useState } from "react";

import { Button } from "@/components/ui/button";
import { downloadPrinterFile } from "@/lib/api/printer-card";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { PrinterFileRead } from "@/types";

/** Save a copy of a print that is stored on the printer. */
export function PrinterFileDownload({
  file,
  disabled,
}: {
  file: PrinterFileRead;
  disabled: boolean;
}) {
  const [saving, setSaving] = useState(false);
  async function save() {
    setSaving(true);
    try {
      await downloadPrinterFile(file);
    } catch (cause) {
      toast.error(cause);
    } finally {
      setSaving(false);
    }
  }
  return (
    <Button size="sm" variant="outline" loading={saving} disabled={disabled} onClick={save}>
      {uiText("Download")}
    </Button>
  );
}
