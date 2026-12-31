import { Loader2 } from "lucide-react";

import { useI18n, useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { UploadMode } from "@/lib/upload-seed";

/** Why nothing can be sent yet, for each way of choosing files. */
export function NothingToUpload({ id, kind }: { id: string; kind: UploadMode }) {
  useUiLocale();
  return (
    <p id={id} className="self-center text-xs text-muted-foreground">
      {kind === "bulk"
        ? uiText("Add a model file to upload.")
        : kind === "zip"
          ? uiText("Choose a ZIP archive to prepare.")
          : uiText("Choose a model or G-code file to upload.")}
    </p>
  );
}

/** What the upload button does with what is chosen now. */
export function UploadSubmitLabel({
  kind,
  working,
  reviewsFolder,
  modelCount,
  onboarding,
}: {
  kind: UploadMode;
  working: boolean;
  reviewsFolder: boolean;
  modelCount: number;
  onboarding: boolean;
}) {
  const { t } = useI18n();
  if (working)
    return (
      <>
        <Loader2 className="h-4 w-4 animate-spin" />
        {kind === "zip" ? uiText("Preparing archive…") : uiText("Working…")}
      </>
    );
  if (kind === "zip") return uiText("Prepare archive");
  if (kind === "bulk" && reviewsFolder) return uiText("Prepare folder review");
  if (kind === "bulk" && modelCount > 0)
    return uiText("counts.uploadModels", { count: modelCount });
  if (kind === "files" && onboarding) return t("setup.addModel");
  return uiText("Upload to Library");
}
