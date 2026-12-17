import { cn } from "@/lib/utils";

/** The hub's radius and the flange's inner edge, in the 24-unit drawing. */
const HUB = 4.5;
const RIM = 9.25;

/** The spacing of the drawn turns of filament. */
const TURN = 1.25;

function turns(wound: number): number[] {
  const radii: number[] = [];
  for (let radius = HUB + TURN; radius < wound - TURN / 2; radius += TURN) radii.push(radius);
  return radii;
}

/**
 * A spool seen from the front: the filament wound on it in its own colour,
 * thinner as the spool empties, between the flange and the hub. An unknown
 * amount draws a full spool; an unknown colour draws the neutral.
 */
export function SpoolMark({
  color,
  percent,
  className,
}: {
  color: string | null;
  percent: number | null;
  className?: string;
}) {
  const fraction = percent === null ? 1 : Math.max(0, Math.min(100, percent)) / 100;
  const wound = HUB + (RIM - HUB) * fraction;
  return (
    <svg viewBox="0 0 24 24" aria-hidden className={cn("size-8 shrink-0", className)}>
      <circle
        cx={12}
        cy={12}
        r={11.25}
        className="fill-muted stroke-border-strong"
        strokeWidth={1}
      />
      {fraction > 0 && (
        <circle
          cx={12}
          cy={12}
          r={wound}
          className={color ? undefined : "fill-muted-foreground/50"}
          style={color ? { fill: color } : undefined}
        />
      )}
      {/* Turns of filament: faint even rings that read as winding on any colour. */}
      {turns(wound).map((radius) => (
        <circle
          key={radius}
          cx={12}
          cy={12}
          r={radius}
          fill="none"
          className="stroke-card/40"
          strokeWidth={0.4}
        />
      ))}
      <circle cx={12} cy={12} r={HUB} className="fill-card stroke-border-strong" strokeWidth={1} />
      <circle cx={12} cy={12} r={1.75} className="fill-background" />
    </svg>
  );
}
