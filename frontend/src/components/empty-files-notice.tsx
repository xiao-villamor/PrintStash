import { Button } from "@/components/ui/button";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/** Names the chosen files that hold nothing, before they are sent. */
export function EmptyFilesNotice({
  files,
  onRemove,
}: {
  files: readonly File[];
  onRemove: (() => void) | null;
}) {
  const locale = useUiLocale();
  if (files.length === 0) return null;
  return (
    <div
      role="alert"
      className="mt-4 flex flex-wrap items-center gap-3 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive"
    >
      <span className="min-w-0 flex-1 wrap-anywhere">
        {uiText("uploads.empty.named", {
          names: new Intl.ListFormat(locale).format(files.map(({ name }) => name)),
        })}
      </span>
      {onRemove && (
        <Button type="button" variant="outline" size="xs" onClick={onRemove}>
          {uiText("uploads.empty.remove")}
        </Button>
      )}
    </div>
  );
}
