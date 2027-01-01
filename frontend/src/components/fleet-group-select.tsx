import {
  groupOptionName,
  groupOptionValue,
  printerGroup,
  type FleetScope,
} from "@/components/fleet-scope";
import { uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";

export function FleetGroupSelect({
  printers,
  group,
  onChange,
  className,
}: {
  printers: readonly PrinterRead[];
  group: string | null;
  onChange: (scope: FleetScope) => void;
  className: string;
}) {
  const values = new Set(printers.map((printer) => groupOptionValue(printerGroup(printer))));
  if (group !== null) values.add(group);
  const options = [...values]
    .map((value) => ({ value, name: groupOptionName(value) }))
    .sort((a, b) => (a.name === null ? 1 : b.name === null ? -1 : a.name.localeCompare(b.name)));
  return (
    <select
      aria-label={uiText("Group")}
      value={group ?? ""}
      onChange={(event) => onChange({ printer: null, group: event.target.value || null })}
      className={className}
    >
      <option value="">{uiText("All groups")}</option>
      {options.map(({ value, name }) => (
        <option key={value} value={value}>
          {name ?? uiText("Ungrouped")}
        </option>
      ))}
    </select>
  );
}
