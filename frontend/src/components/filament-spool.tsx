import { spoolDisplayColor } from "@/features/printers/spool-display";
import { SpoolMark } from "@/features/printers/spool-mark";

export function FilamentSpool({
  colorHex,
  className,
}: {
  colorHex: string | null;
  className: string;
}) {
  const color = spoolDisplayColor(colorHex);
  return (
    <span className="shrink-0" title={color?.label}>
      <SpoolMark color={color?.hex ?? null} percent={null} className={className} />
      {color && <span className="sr-only">{color.label}</span>}
    </span>
  );
}
