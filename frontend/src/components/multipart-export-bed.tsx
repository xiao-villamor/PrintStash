import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import {
  BED_RANGE,
  bedOfPrinter,
  parseLength,
  SPACING_RANGE,
  type BedDraft,
  type KnownBed,
} from "@/features/library/multipart-export";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText, type MessageKey } from "@/lib/locale";
import { cn } from "@/lib/utils";

type LengthField = "width" | "depth" | "spacing";

const FIELDS = [
  { field: "width", label: "multipart.export.bedWidth", range: BED_RANGE },
  { field: "depth", label: "multipart.export.bedDepth", range: BED_RANGE },
  { field: "spacing", label: "multipart.export.spacing", range: SPACING_RANGE },
] as const satisfies {
  field: LengthField;
  label: MessageKey;
  range: { min: number; max: number };
}[];

export function MultipartExportBed({
  bed,
  known,
  onChange,
}: {
  bed: BedDraft;
  known: readonly KnownBed[];
  onChange: (bed: BedDraft) => void;
}) {
  useUiLocale();
  const chosen = known.find((printer) => printer.printerId === bed.printerId);

  function edit(field: LengthField, value: string) {
    const printerId = field === "spacing" ? bed.printerId : null;
    onChange({ ...bed, printerId, [field]: value });
  }

  return (
    <div
      className={cn(
        "grid shrink-0 gap-3",
        known.length > 0 ? "sm:grid-cols-[minmax(0,1fr)_repeat(3,8rem)]" : "sm:grid-cols-3",
      )}
    >
      {known.length > 0 && (
        <FormField label={uiText("Printer")} htmlFor="export-printer">
          <select
            id="export-printer"
            className={inputClasses}
            value={chosen?.printerId ?? ""}
            onChange={(event) => {
              const next = known.find(({ printerId }) => String(printerId) === event.target.value);
              onChange(next ? bedOfPrinter(next, bed.spacing) : { ...bed, printerId: null });
            }}
          >
            <option value="">{uiText("multipart.export.customSize")}</option>
            {known.map(({ printerId, name }) => (
              <option key={printerId} value={printerId}>
                {name}
              </option>
            ))}
          </select>
        </FormField>
      )}
      {FIELDS.map(({ field, label, range }) => (
        <FormField
          key={field}
          label={uiText(label)}
          htmlFor={`export-${field}`}
          error={
            bed[field] !== "" && parseLength(bed[field], range) === null
              ? uiText("multipart.export.range", {
                  min: formatNumber(range.min),
                  max: formatNumber(range.max),
                })
              : undefined
          }
        >
          <Input
            id={`export-${field}`}
            inputMode="decimal"
            className="tabular-nums"
            value={bed[field]}
            onChange={(event) => edit(field, event.target.value)}
          />
        </FormField>
      ))}
    </div>
  );
}
