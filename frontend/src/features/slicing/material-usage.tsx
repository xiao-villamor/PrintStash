import { formatGrams } from "@/lib/format";
import { formatMoney } from "@/lib/currency";
import type { SliceCatalog, SlicePlan, SliceResult } from "@/types/slicing";
import { SpoolCheck } from "./spool-check";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  plan: SlicePlan;
  catalog: SliceCatalog | null;
  result: SliceResult;
}

export function MaterialUsage({ text, plan, catalog, result }: Props) {
  const slots = plan.configuration.filaments;
  if (!slots?.length)
    return (
      <>
        <p className="truncate text-muted-foreground" title={plan.profile.filament}>
          {plan.target?.feed?.spool_name ?? plan.profile.filament}
        </p>
        <SpoolCheck text={text} plan={plan} catalog={catalog} grams={result.grams} />
      </>
    );
  return (
    <ul aria-label={text("partFilaments")} className="space-y-1.5 pt-1.5">
      {slots.map((slot, index) => {
        const supply = index === 0 ? plan.target : plan.additional_materials?.[index - 1];
        const preset =
          index === 0
            ? plan.profile
            : catalog?.profiles.find(
                (p) => p.id === slot.profile_id && p.sha256 === slot.profile_sha256,
              );
        const grams = result.filament_grams?.[index];
        const name =
          supply?.feed?.spool_name ?? supply?.filament?.name ?? preset?.filament ?? slot.profile_id;
        const rate = supply?.filament?.cost_per_kg;
        const label = text("slotName", { number: index + 1 });
        return (
          <li key={index}>
            <div className="flex items-center gap-2">
              <span
                className="size-3 shrink-0 rounded-sm border"
                style={{ backgroundColor: slot.color }}
                title={slot.color}
              />
              <span className="font-medium tabular-nums" aria-label={label}>
                {index + 1}
              </span>
              <span className="min-w-0 flex-1 truncate text-muted-foreground" title={name}>
                {name}
              </span>
              {rate != null && (
                <span className="text-xs text-muted-foreground tabular-nums">
                  {text("slotPrice", { price: formatMoney(rate, plan.currency, { rate: true }) })}
                </span>
              )}
              <span className="font-mono tabular-nums">
                {grams === undefined ? "—" : formatGrams(grams)}
              </span>
            </div>
            {grams !== undefined && (
              <SpoolCheck text={text} plan={plan} catalog={catalog} grams={grams} index={index} />
            )}
          </li>
        );
      })}
    </ul>
  );
}
