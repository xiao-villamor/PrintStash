import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import type { KnownFile } from "@/lib/api/artifact-uploads";
import { useUiLocale } from "@/lib/i18n";
import { inTrash, type KnownFiles } from "@/lib/known-files";
import { uiText, type MessageKey } from "@/lib/locale";

const STATES = {
  live: "uploads.known.live",
  file_trashed: "uploads.known.fileTrashed",
  model_trashed: "uploads.known.modelTrashed",
  file_missing: "uploads.known.fileMissing",
} as const satisfies Record<KnownFile["state"], MessageKey>;

/** Ask before identical bytes are joined to a Model that already has them. */
export function UploadKnownFiles({
  matches,
  addsGcode,
  onBack,
  onUseExisting,
  onOnlyNew,
}: {
  matches: KnownFiles;
  addsGcode: boolean;
  onBack: () => void;
  onUseExisting: () => void;
  onOnlyNew: (() => void) | null;
}) {
  useUiLocale();
  const restores = [...matches.values()].some(inTrash);
  return (
    <Modal
      open
      onClose={onBack}
      title={uiText("uploads.known.title")}
      description={uiText("uploads.known.description")}
      footer={
        <>
          <Button type="button" variant="outline" onClick={onBack}>
            {uiText("uploads.known.back")}
          </Button>
          {onOnlyNew && (
            <Button type="button" variant="outline" onClick={onOnlyNew}>
              {uiText("uploads.known.onlyNew")}
            </Button>
          )}
          <Button type="button" onClick={onUseExisting}>
            {uiText(restores ? "uploads.known.restore" : "uploads.known.use")}
          </Button>
        </>
      }
    >
      <ul className="max-h-80 divide-y divide-border overflow-y-auto rounded-md border border-border">
        {[...matches].map(([file, match]) => (
          <li
            key={`${file.name}:${match.sha256}:${file.lastModified}`}
            className="space-y-2 px-4 py-3 text-sm"
          >
            <p className="wrap-anywhere font-medium">{file.name}</p>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
              <dt className="text-muted-foreground">{uiText("Model")}</dt>
              <dd className="wrap-anywhere">{match.model_name}</dd>
              <dt className="text-muted-foreground">{uiText("Collection")}</dt>
              <dd className="wrap-anywhere">{match.collection_label ?? uiText("None")}</dd>
              <dt className="text-muted-foreground">{uiText("Status")}</dt>
              <dd>{uiText(STATES[match.state])}</dd>
            </dl>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-xs text-muted-foreground">
        {uiText("uploads.known.effect")} {addsGcode && uiText("uploads.known.gcode")}
      </p>
    </Modal>
  );
}
