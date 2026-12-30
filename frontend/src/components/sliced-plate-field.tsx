import type { UseQueryResult } from "@tanstack/react-query";
import { plateFacts } from "@/components/print-dialog";
import { ReadFailure } from "@/components/read-failure";
import { ChoiceField } from "@/components/ui/choice-field";
import type { GcodePlates } from "@/lib/api/plates";
import { uiText } from "@/lib/locale";

function plateNumber(plate: number) {
  return uiText("Plate {value1}", { value1: String(plate).padStart(2, "0") });
}

/** The plate of a revision: a choice when it holds several, a card when it holds one. */
export function SlicedPlateField({
  sliced,
  query,
  value,
  facts,
  previewed,
  onChange,
  disabled,
}: {
  sliced: boolean;
  query: UseQueryResult<GcodePlates>;
  value: number | null;
  /** The estimate of the chosen plate, corrected by the printer's history. */
  facts: readonly string[];
  /** The plate the reader was looking at before opening the dialog. */
  previewed?: number | null;
  onChange: (plate: number) => void;
  disabled?: boolean;
}) {
  if (!sliced) return <SinglePlate label={uiText("Single plate")} facts={facts} />;
  if (query.isError)
    return (
      <ReadFailure
        title={uiText("Couldn’t load sliced plates")}
        error={query.error}
        onRetry={() => void query.refetch()}
        retrying={query.isFetching}
      />
    );
  if (query.isPending) return <p role="status">{uiText("Loading sliced plates…")}</p>;
  const { plates, identities, plate_metadata } = query.data;
  if (plates.length === 0)
    return (
      <p role="alert">
        {uiText(
          "This 3MF has no sliced G-code. Slice it in Bambu Studio or OrcaSlicer, then upload the sliced file.",
        )}
      </p>
    );
  if (plates.length === 1) return <SinglePlate label={plateNumber(plates[0])} facts={facts} />;
  return (
    <ChoiceField
      label={uiText("Sliced plate")}
      value={value}
      disabled={disabled}
      options={plates.map((plate) => {
        const name = identities?.find((identity) => identity.number === plate)?.name;
        const estimate = plate_metadata?.find((row) => row.number === plate)?.metadata;
        return {
          value: plate,
          label: name ? `${plateNumber(plate)} · ${name}` : plateNumber(plate),
          description: [
            ...plateFacts(estimate),
            ...(previewed === plate ? [uiText("Selected in preview")] : []),
          ].join(" · "),
        };
      })}
      onChange={onChange}
    />
  );
}

/** The one plate a file has, shown as the same card a plate choice would use. */
function SinglePlate({ label, facts }: { label: string; facts: readonly string[] }) {
  return (
    <fieldset className="min-w-0">
      <legend className="mb-1.5 text-field font-medium">{uiText("Sliced plate")}</legend>
      <div className="flex min-w-0 items-center justify-between gap-3 rounded-md border border-border px-3 py-2.5 text-sm">
        <span className="min-w-0 font-medium wrap-anywhere">{label}</span>
        {facts.length > 0 && (
          <span className="shrink-0 text-xs text-muted-foreground">{facts.join(" · ")}</span>
        )}
      </div>
    </fieldset>
  );
}
