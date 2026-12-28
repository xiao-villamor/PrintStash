import { spoolDisplayColor } from "@/features/printers/spool-display";

/** A filament's color. An empty circle would read as a radio button, so no color draws nothing. */
export function FilamentDot({ colorHex }: { colorHex: string | null }) {
  const color = spoolDisplayColor(colorHex);
  if (!color) return null;
  return (
    <span
      className="block size-3 shrink-0 rounded-full border border-border-strong"
      style={{ backgroundColor: color.hex }}
      title={color.label}
    >
      <span className="sr-only">{color.label}</span>
    </span>
  );
}
