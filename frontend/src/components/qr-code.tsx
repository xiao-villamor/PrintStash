import { encode } from "uqr";

import { cn } from "@/lib/utils";
import "./qr-code.css";

const QUIET_ZONE = 4;

function modulesPath(rows: boolean[][]): string {
  return rows
    .flatMap((row, y) => row.flatMap((dark, x) => (dark ? [`M${x} ${y}h1v1h-1z`] : [])))
    .join("");
}

/** Dark on light in both themes, or some cameras cannot read it. */
export function QrCode({
  value,
  label,
  className,
}: {
  value: string;
  label: string;
  className?: string;
}) {
  const { data, size } = encode(value, { ecc: "M", border: QUIET_ZONE });
  return (
    <svg
      role="img"
      aria-label={label}
      viewBox={`0 0 ${size} ${size}`}
      className={cn("qr-code rounded-md", className)}
    >
      <path d={modulesPath(data)} fill="currentColor" />
    </svg>
  );
}
