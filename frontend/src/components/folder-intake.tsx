import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/** Whether a chosen folder is reviewed first or sent as separate Models. */
export function FolderIntake({
  reviewable,
  reviewed,
  onReviewed,
}: {
  reviewable: boolean;
  reviewed: boolean;
  onReviewed: (reviewed: boolean) => void;
}) {
  useUiLocale();
  return (
    <fieldset className="mb-4 space-y-2 rounded border border-border p-3 text-sm">
      <legend className="px-1 font-medium">{uiText("Folder intake")}</legend>
      {reviewable && (
        <label className="flex items-center gap-2">
          <input
            type="radio"
            name="folder-intake"
            checked={reviewed}
            onChange={() => onReviewed(true)}
          />
          {uiText("Review grouping and guides before importing")}
        </label>
      )}
      <label className="flex items-center gap-2">
        <input
          type="radio"
          name="folder-intake"
          checked={!reviewed}
          onChange={() => onReviewed(false)}
        />
        {uiText("Import separate Models directly")}
      </label>
      <p className="text-muted-foreground">
        {reviewed
          ? uiText(
              "Next: choose separate Models or a Multipart, edit piece names and select Documents. Files use managed storage.",
            )
          : uiText(
              "Only Model files will be imported. Images, guides and other files will be omitted.",
            )}
      </p>
    </fieldset>
  );
}
