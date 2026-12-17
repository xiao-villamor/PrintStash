/**
 * A spool mark winds the filament in the spool's own colour, thinner as the
 * spool empties; an unknown amount draws a full spool and an unknown colour
 * the neutral.
 */
import "@testing-library/jest-dom/vitest";
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SpoolMark } from "@/features/printers/spool-mark";

function filament(color: string | null, percent: number | null) {
  const { container } = render(<SpoolMark color={color} percent={percent} />);
  // The flange is drawn first and the filament straight after it.
  const wound = container.querySelectorAll("circle")[1];
  if (!wound) throw new Error("no filament drawn");
  return wound;
}

describe("SpoolMark", () => {
  it("winds less filament on an emptier spool", () => {
    const full = Number(filament("#2563EB", 100).getAttribute("r"));
    const half = Number(filament("#2563EB", 50).getAttribute("r"));
    const unknown = Number(filament("#2563EB", null).getAttribute("r"));

    expect(half).toBeLessThan(full);
    expect(unknown).toBe(full);
  });

  it("draws the filament in the spool's colour, or the neutral without one", () => {
    expect(filament("#2563EB", 80)).toHaveStyle({ fill: "#2563EB" });
    expect(filament(null, 80)).toHaveClass("fill-muted-foreground/50");
  });

  it("leaves an empty spool bare", () => {
    const { container } = render(<SpoolMark color="#2563EB" percent={0} />);

    expect(container.querySelector('circle[style*="fill"]')).toBeNull();
  });
});
