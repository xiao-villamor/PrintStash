import { useMemo } from "react";
import { OptionPicker } from "@/components/ui/option-picker";
import {
  buildSpoolSearchIndex,
  spoolDisplayColor,
  spoolIdentityLabel,
  spoolLocationLabel,
  spoolMatcher,
  spoolWeight,
} from "@/features/printers/spool-display";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { SpoolRead } from "@/types";

const NO_SPOOL = "none";

export function SpoolPicker({
  inventory,
  label,
  value,
  selectionChanged,
  onChange,
  disabled,
  clearLabel = uiText("No spool"),
  canSelect,
  recorded,
}: {
  inventory: readonly SpoolRead[];
  label: string;
  value: number | null;
  selectionChanged?: boolean;
  onChange: (id: number | null) => void;
  disabled?: boolean;
  clearLabel?: string;
  canSelect?: (spool: SpoolRead) => boolean;
  recorded?: { label: string; selected: boolean; onSelect: () => void };
}) {
  const locale = useUiLocale();
  const search = useMemo(() => buildSpoolSearchIndex(inventory, locale), [inventory, locale]);
  const selected = selectionChanged ? undefined : inventory.find((spool) => spool.id === value);
  const options = [
    { value: NO_SPOOL, label: clearLabel } as const,
    ...inventory.map((spool) => {
      const name = spool.filament_name?.trim() || spool.name?.trim() || null;
      return {
        value: spool.id,
        label: spoolIdentityLabel(spool.id, name),
        disabled: canSelect && !canSelect(spool),
        description: [
          spool.material,
          spool.vendor_name,
          spoolDisplayColor(spool.color_hex, locale)?.label,
          spoolLocationLabel(spool),
          uiText("materials.remainingWeight", { weight: spoolWeight(spool.remaining_weight) }),
        ]
          .filter(Boolean)
          .join(" · "),
      };
    }),
  ];

  return (
    <OptionPicker<number | typeof NO_SPOOL>
      label={label}
      searchPlaceholder={uiText("Search spools")}
      selectedDescription={selected && spoolLocationLabel(selected)}
      value={selectionChanged ? null : (value ?? NO_SPOOL)}
      disabled={disabled}
      other={recorded}
      options={options}
      filterOptions={(choices, query) => {
        const matches = spoolMatcher(search, query, locale);
        const term = query.trim().toLocaleLowerCase();
        return choices.filter(({ value }) =>
          value === NO_SPOOL ? clearLabel.toLocaleLowerCase().includes(term) : matches(value),
        );
      }}
      onChange={(id) => onChange(id === NO_SPOOL ? null : id)}
    />
  );
}
