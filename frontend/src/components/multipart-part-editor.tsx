import { ArrowDown, ArrowUp } from "lucide-react";

import { Count, Cover } from "@/components/multipart-model-presentation";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { fieldProblem, wholeNumberProblem } from "@/lib/whole-number";
import { cn } from "@/lib/utils";
import { modelLabel } from "@/lib/multipart-model-presentation";
import type { MultipartModelCandidate, MultipartPartRead } from "@/types";

const MAX_PART_QUANTITY = 10_000;

export function MemberRow({ model }: { model: MultipartModelCandidate }) {
  useUiLocale();
  const { t } = useI18n();
  const label = modelLabel(model, t("multipart.unavailable"));
  const legacyLabel = model.available ? model.legacy_label : null;
  const content = (
    <div className="flex min-w-0 items-center gap-3">
      <span className="library-preview h-14 w-14 shrink-0 overflow-hidden rounded-lg border border-border">
        <Cover src={model.thumbnail_url} alt="" />
      </span>
      <span className="min-w-0">
        <span
          className={cn(
            "block break-words text-sm font-medium",
            !model.available && "text-muted-foreground",
          )}
        >
          {label}
        </span>
        {legacyLabel && (
          <span className="block truncate text-xs text-muted-foreground">{legacyLabel}</span>
        )}
        <span className="block text-xs text-muted-foreground">
          <Count
            count={model.source_file_count}
            one={t("multipart.sourceFile")}
            many={t("multipart.sourceFiles")}
          />{" "}
          ·{" "}
          <Count
            count={model.gcode_revision_count}
            one={t("multipart.gcodeRevision")}
            many={t("multipart.gcodeRevisions")}
          />
        </span>
      </span>
    </div>
  );
  return model.available ? (
    <Link
      href={`/models/${model.id}`}
      className="min-w-0 flex-1 rounded-sm hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {content}
    </Link>
  ) : (
    <div className="min-w-0 flex-1">{content}</div>
  );
}

export function MultipartPartEditor({
  part,
  index,
  onName,
  onQuantity,
  onRemoveModel,
  onRemovePart,
  onOpenPicker,
  onMoveUp,
  onMoveDown,
  canMoveDown,
  nameTaken,
}: {
  part: MultipartPartRead;
  index: number;
  nameTaken: boolean;
  onName: (name: string) => void;
  onQuantity: (quantity: number) => void;
  onRemoveModel: (choiceId: number | undefined, modelId: number) => void;
  onRemovePart: () => void;
  onOpenPicker: () => void;
  onMoveUp: () => void;
  onMoveDown: () => void;
  canMoveDown: boolean;
}) {
  useUiLocale();
  const { t } = useI18n();
  return (
    <fieldset
      className="@container/part relative min-w-0 overflow-hidden rounded-lg border border-border bg-card"
      aria-labelledby={`multipart-part-${part.id}`}
    >
      <legend className="sr-only">{part.name}</legend>
      <div className="grid grid-cols-[auto_minmax(0,1fr)] items-start gap-x-3 gap-y-2 border-b border-border bg-muted/30 px-4 py-3 @min-[38rem]/part:grid-cols-[auto_minmax(0,1fr)_8rem_auto] @min-[38rem]/part:items-end">
        <span className="mb-2 flex h-6 w-6 shrink-0 items-center justify-center bg-muted text-xs font-semibold text-foreground">
          {index + 1}
        </span>
        <FormField
          label={t("multipart.partName")}
          htmlFor={`multipart-part-${part.id}`}
          className="flex-1"
        >
          <Input
            id={`multipart-part-${part.id}`}
            required
            maxLength={128}
            ref={fieldProblem(nameTaken ? t("multipart.partNameTaken") : "")}
            value={part.name}
            onChange={(event) => onName(event.target.value)}
            placeholder={t("multipart.partNamePlaceholder")}
          />
        </FormField>
        <FormField
          label={t("build.quantity")}
          htmlFor={`multipart-part-${part.id}-quantity`}
          className="col-start-2 @min-[38rem]/part:col-start-3 @min-[38rem]/part:row-start-1"
        >
          <Input
            id={`multipart-part-${part.id}-quantity`}
            type="number"
            required
            min={1}
            max={MAX_PART_QUANTITY}
            ref={fieldProblem(wholeNumberProblem(part.quantity, 1, MAX_PART_QUANTITY))}
            value={part.quantity}
            onChange={(event) => onQuantity(Number(event.target.value))}
          />
        </FormField>
        <div className="col-start-2 flex flex-wrap items-center gap-1 @min-[38rem]/part:col-start-4 @min-[38rem]/part:row-start-1">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={onMoveUp}
            disabled={index === 0}
            aria-label={`${t("multipart.moveUp")}: ${part.name}`}
            className="h-11 w-11 @min-[38rem]/part:h-9 @min-[38rem]/part:w-9"
          >
            <ArrowUp className="h-4 w-4" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={onMoveDown}
            disabled={!canMoveDown}
            aria-label={`${t("multipart.moveDown")}: ${part.name}`}
            className="h-11 w-11 @min-[38rem]/part:h-9 @min-[38rem]/part:w-9"
          >
            <ArrowDown className="h-4 w-4" />
          </Button>
          <Button
            type="button"
            variant="danger"
            size="sm"
            onClick={onRemovePart}
            aria-label={`${t("multipart.removePart")}: ${index + 1}`}
            className="h-auto min-h-11 max-w-full whitespace-normal text-xs @min-[38rem]/part:min-h-9"
          >
            {t("multipart.removePart")}
          </Button>
        </div>
      </div>
      <div className="mx-5 mb-2 mt-3 space-y-4 @min-[34rem]/part:pl-8">
        {part.models.map((model) => (
          <div
            key={model.choice_id ?? `${model.id}-${model.source_file_id ?? "new"}`}
            className="flex flex-col gap-2 @min-[34rem]/part:flex-row @min-[34rem]/part:items-center @min-[34rem]/part:gap-3"
          >
            <MemberRow model={model} />
            <Button
              type="button"
              variant="danger"
              size="sm"
              onClick={() => onRemoveModel(model.choice_id, model.id)}
              aria-label={`${t("multipart.removeModel")}: ${model.available ? modelLabel(model, t("multipart.unavailable")) : t("multipart.unavailable")}`}
              className="h-auto min-h-11 max-w-full self-end whitespace-normal text-xs @min-[34rem]/part:min-h-9 @min-[34rem]/part:max-w-44 @min-[34rem]/part:self-center"
            >
              {t("multipart.removeModel")}
            </Button>
          </div>
        ))}
      </div>
      <div className="px-5 pb-3 @min-[34rem]/part:pl-13">
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={onOpenPicker}
          className="h-11 @min-[38rem]/part:h-9"
        >
          {t("multipart.addVariant")}
        </Button>
      </div>
    </fieldset>
  );
}
