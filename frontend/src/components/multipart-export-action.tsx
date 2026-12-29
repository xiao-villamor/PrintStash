import { useState } from "react";

import { DeferredDialog } from "@/components/deferred-dialog";
import { Button } from "@/components/ui/button";
import { lazyImport } from "@/lib/lazy-component";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

const MultipartExportDialog = lazyImport(() =>
  import("@/components/multipart-export-dialog").then((module) => ({
    default: module.MultipartExportDialog,
  })),
);

/** The Export 3MF command of a set. Every opening starts from the saved set. */
export function MultipartExportAction({
  set,
  className,
}: {
  set: { id: number; name: string };
  className?: string;
}) {
  useUiLocale();
  const [open, setOpen] = useState(false);
  const [opening, setOpening] = useState(0);
  const close = () => setOpen(false);
  return (
    <>
      <Button
        type="button"
        variant="outline"
        size="sm"
        className={className}
        onClick={() => {
          setOpening((current) => current + 1);
          setOpen(true);
        }}
      >
        {uiText("multipart.export.action")}
      </Button>
      <DeferredDialog open={open} title={uiText("multipart.export.action")} onClose={close}>
        <MultipartExportDialog key={opening} set={set} open={open} onClose={close} />
      </DeferredDialog>
    </>
  );
}
