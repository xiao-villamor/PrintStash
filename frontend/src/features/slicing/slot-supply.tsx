import { inputClasses } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { FilamentSlot, SliceCatalog, SlotMaterial } from "@/types/slicing";
import { resolveSlot } from "./materials";
import type { SliceText } from "./text";

interface Props {
  slot: FilamentSlot;
  catalog: SliceCatalog;
  printerId: number | null;
  text: SliceText;
  onChange: (slot: FilamentSlot) => void;
}

function key(supply: SlotMaterial) {
  return "feed_id" in supply ? `feed:${supply.feed_id}` : `profile:${supply.filament_profile_id}`;
}

export function SlotSupply({ slot, catalog, printerId, text, onChange }: Props) {
  const options = resolveSlot(slot, catalog, printerId);
  const { supply, ...base } = slot;
  if (!supply && !options?.feeds.length && !options?.materials.length) return null;
  const choices = [
    ...(options?.feeds ?? []).map((feed) => ({
      label: `${feed.label} · ${feed.spool_name ?? feed.material}`,
      assignment: { feed_id: feed.id, spool_id: feed.spool_id },
    })),
    ...(options?.materials ?? []).map((row) => ({
      label: row.name,
      assignment: { filament_profile_id: row.id },
    })),
  ];
  const stale = !options || options.stale;
  return (
    <select
      className={cn(inputClasses, "h-8 truncate px-2 py-1")}
      aria-label={`${text("inventory")} · ${slot.color}`}
      aria-invalid={stale}
      value={stale ? "unavailable" : supply ? key(supply) : ""}
      onChange={(event) => {
        const choice = choices.find((item) => key(item.assignment) === event.target.value);
        onChange(choice ? { ...base, supply: choice.assignment } : base);
      }}
    >
      {stale && (
        <option value="unavailable" disabled>
          {uiText("Unavailable")}
        </option>
      )}
      <option value="">{text("presetOnly")}</option>
      {choices.map(({ assignment, label }) => (
        <option key={key(assignment)} value={key(assignment)}>
          {label}
        </option>
      ))}
    </select>
  );
}
