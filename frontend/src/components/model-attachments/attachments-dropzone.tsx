import { Loader2, Upload } from "lucide-react";

import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

export function AttachmentsDropzone({
  busy,
  dragging,
  onPick,
}: {
  busy: boolean;
  dragging: boolean;
  onPick: () => void;
}) {
  return (
    <Button
      type="button"
      variant="ghost"
      disabled={busy}
      aria-busy={busy}
      onClick={onPick}
      className={cn(
        "h-auto min-h-40 w-full flex-col gap-2 rounded-lg border border-dashed px-4 py-6 text-center whitespace-normal hover:border-primary hover:bg-muted",
        dragging ? "border-primary bg-accent" : "border-border-strong bg-card",
      )}
    >
      <span
        className="flex size-8 items-center justify-center rounded-md bg-muted text-muted-foreground"
        aria-hidden
      >
        {busy ? <Loader2 className="size-4 animate-spin" /> : <Upload className="size-4" />}
      </span>
      <span className="text-sm font-medium">
        {uiText(
          busy
            ? "Uploading attachments…"
            : dragging
              ? "Drop files to attach"
              : "Drop files here or click to upload",
        )}
      </span>
      <span className="text-sm font-normal text-muted-foreground">
        {uiText("Assembly guides, photos, or other supporting files.")}
      </span>
    </Button>
  );
}
