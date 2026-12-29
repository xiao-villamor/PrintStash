import { encode } from "uqr";

const QUIET_ZONE = 4;

function modulesPath(rows: boolean[][]): string {
  return rows
    .flatMap((row, y) => row.flatMap((dark, x) => (dark ? [`M${x} ${y}h1v1h-1z`] : [])))
    .join("");
}

/** Dark on light in both themes, or some cameras cannot read it. */
export function QrCode({ value, label }: { value: string; label: string }) {
  const { data, size } = encode(value, { ecc: "M", border: QUIET_ZONE });
  return (
    <svg
      role="img"
      aria-label={label}
      viewBox={`0 0 ${size} ${size}`}
      className="settings-qr size-56 rounded-md"
    >
      <path d={modulesPath(data)} fill="currentColor" />
    </svg>
  );
}
