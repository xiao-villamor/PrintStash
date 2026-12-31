import { Copy } from "lucide-react";
import { Button } from "@/components/ui/button";
import { copyText } from "@/lib/clipboard";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";

/** Copies text a person may be about to give up. `label` says whose text it is. */
export function CopyTextButton({ text, label }: { text: string; label: string }) {
  async function copy() {
    try {
      await copyText(text);
      toast.success(uiText("Copied"));
    } catch {
      toast.error(uiText("Copy failed. Select the text and copy it manually."));
    }
  }
  return (
    <Button
      type="button"
      variant="outline"
      size="xs"
      aria-label={label}
      onClick={() => void copy()}
    >
      <Copy className="size-4" aria-hidden />
      {uiText("Copy")}
    </Button>
  );
}
