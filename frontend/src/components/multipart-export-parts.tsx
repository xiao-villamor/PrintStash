import { Checkbox } from "@/components/ui/checkbox";
import { Input, inputClasses } from "@/components/ui/input";
import {
  MAX_QUANTITY,
  parseQuantity,
  type PartChoice,
  type PartChoices,
} from "@/features/library/multipart-export";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type {
  ExportFileRead,
  ExportPartRead,
  ExportRefusal,
  PlannedLeftOut,
} from "@/types/multipart-exports";

const COLUMNS = "grid grid-cols-[1.5rem_minmax(0,1fr)_7.5rem_5rem] items-center gap-x-3 px-3";

function refusalText(reason: ExportRefusal | null): string {
  return uiText(
    reason === "unsupported_format"
      ? "multipart.export.unsupportedFormat"
      : "multipart.export.noMesh",
  );
}

function fileLabel(file: ExportFileRead): string {
  return `${file.model_name} · ${file.filename}`;
}

function sizeText(file: ExportFileRead): string {
  if (file.width_mm === null || file.depth_mm === null)
    return uiText("multipart.export.sizeUnknown");
  const length = (value: number) => formatNumber(value, { maximumFractionDigits: 1 });
  return uiText("multipart.export.size", {
    width: length(file.width_mm),
    depth: length(file.depth_mm),
  });
}

function PartRow({
  part,
  choice,
  leftOut,
  onChange,
}: {
  part: ExportPartRead;
  choice: PartChoice;
  leftOut: PlannedLeftOut | undefined;
  onChange: (change: Partial<PartChoice>) => void;
}) {
  const file = part.files.find((candidate) => candidate.id === choice.fileId) ?? part.files[0];
  return (
    <li className={cn(COLUMNS, "py-2")}>
      <Checkbox
        checked={choice.included}
        onChange={(included) => onChange({ included })}
        ariaLabel={uiText("multipart.export.include", { part: part.name })}
      />
      <div className={cn("min-w-0", !choice.included && "text-muted-foreground")}>
        <p className="truncate text-sm font-medium" title={part.name}>
          {part.name}
        </p>
        {part.files.length > 1 ? (
          <select
            className={cn(inputClasses, "mt-1")}
            aria-label={uiText("multipart.export.fileFor", { part: part.name })}
            value={choice.fileId}
            disabled={!choice.included}
            onChange={(event) => onChange({ fileId: Number(event.target.value) })}
          >
            {part.files.map((candidate) => (
              <option key={candidate.id} value={candidate.id}>
                {fileLabel(candidate)}
              </option>
            ))}
          </select>
        ) : (
          <p className="truncate text-xs text-muted-foreground" title={fileLabel(file)}>
            {file.filename}
          </p>
        )}
        {choice.included && leftOut && (
          <p className="text-sm text-warning">
            {leftOut.reason === "too_large"
              ? uiText("multipart.export.tooLarge")
              : uiText("multipart.export.noRoom", { count: leftOut.quantity })}
          </p>
        )}
      </div>
      <p className="text-right text-xs tabular-nums text-muted-foreground">{sizeText(file)}</p>
      <Input
        inputMode="numeric"
        className="text-right tabular-nums"
        aria-label={uiText("multipart.export.quantityOf", { part: part.name })}
        aria-invalid={choice.included && parseQuantity(choice.quantity) === null}
        maxLength={String(MAX_QUANTITY).length}
        value={choice.quantity}
        disabled={!choice.included}
        onChange={(event) => onChange({ quantity: event.target.value })}
      />
    </li>
  );
}

function RefusedRow({ part }: { part: ExportPartRead }) {
  return (
    <li className={cn(COLUMNS, "py-2 text-muted-foreground")}>
      <Checkbox
        checked={false}
        disabled
        onChange={() => {}}
        ariaLabel={uiText("multipart.export.include", { part: part.name })}
      />
      <div className="col-span-3 min-w-0">
        <p className="truncate text-sm font-medium" title={part.name}>
          {part.name}
        </p>
        <p className="text-xs">{refusalText(part.reason)}</p>
      </div>
    </li>
  );
}

export function MultipartExportParts({
  parts,
  choices,
  leftOut,
  onChange,
}: {
  parts: readonly ExportPartRead[];
  choices: PartChoices;
  leftOut: readonly PlannedLeftOut[];
  onChange: (choices: PartChoices) => void;
}) {
  useUiLocale();
  const included = [...choices.values()].filter((choice) => choice.included);
  const allIncluded = choices.size > 0 && included.length === choices.size;
  const pieces = included.reduce((sum, { quantity }) => sum + (parseQuantity(quantity) ?? 0), 0);

  return (
    <section
      aria-label={uiText("multipart.partsHeading")}
      className="flex min-h-48 flex-1 flex-col overflow-hidden rounded-lg border border-border"
    >
      <div
        className={cn(
          COLUMNS,
          "shrink-0 overflow-hidden border-b border-border bg-muted/50 py-2 text-sm [scrollbar-gutter:stable]",
        )}
      >
        <Checkbox
          checked={allIncluded}
          disabled={choices.size === 0}
          onChange={(value) =>
            onChange(
              new Map([...choices].map(([id, choice]) => [id, { ...choice, included: value }])),
            )
          }
          ariaLabel={uiText("inbox.selectAll")}
        />
        <p className="min-w-0 truncate tabular-nums">
          {uiText("multipart.export.selected", { selected: included.length, total: parts.length })}
          <span className="text-muted-foreground">
            {" · "}
            {uiText("multipart.export.pieces", { count: pieces })}
          </span>
        </p>
        <span className="text-right text-xs text-muted-foreground">
          {uiText("multipart.export.sizeHeading")}
        </span>
        <span className="text-right text-xs text-muted-foreground">{uiText("Quantity")}</span>
      </div>
      <ul className="min-h-0 flex-1 divide-y divide-border overflow-y-auto [scrollbar-gutter:stable]">
        {parts.map((part) => {
          const choice = choices.get(part.id);
          return choice ? (
            <PartRow
              key={part.id}
              part={part}
              choice={choice}
              leftOut={leftOut.find(({ part_id }) => part_id === part.id)}
              onChange={(change) =>
                onChange(new Map(choices).set(part.id, { ...choice, ...change }))
              }
            />
          ) : (
            <RefusedRow key={part.id} part={part} />
          );
        })}
      </ul>
    </section>
  );
}
