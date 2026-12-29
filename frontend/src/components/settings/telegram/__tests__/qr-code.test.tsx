/** The drawing a phone reads: exactly the link, with the empty margin a camera needs. */
import { render, screen } from "@testing-library/react";
import { encode } from "uqr";
import { describe, expect, it } from "vitest";
import { QrCode } from "@/components/settings/telegram/qr-code";

const LINK = "https://t.me/workshop_bot?start=Zm9yLWEtdGVzdC1vbmx5LTAxMjM0NTY3";

function drawnModules(): Set<string> {
  const path = screen.getByRole("img", { name: "QR" }).querySelector("path");
  const drawing = path?.getAttribute("d") ?? "";
  return new Set([...drawing.matchAll(/M(\d+) (\d+)h1v1h-1z/g)].map(([, x, y]) => `${x},${y}`));
}

describe("QrCode", () => {
  it("draws the modules of its value", () => {
    render(<QrCode value={LINK} label="QR" />);

    const expected = encode(LINK, { ecc: "M", border: 4 }).data.flatMap((row, y) =>
      row.flatMap((dark, x) => (dark ? [`${x},${y}`] : [])),
    );
    expect(drawnModules()).toEqual(new Set(expected));
  });

  it("changes with its value", () => {
    const { rerender } = render(<QrCode value={LINK} label="QR" />);
    const before = drawnModules();

    rerender(<QrCode value={`${LINK}x`} label="QR" />);

    expect(drawnModules()).not.toEqual(before);
  });

  it("leaves four empty modules around the code", () => {
    render(<QrCode value={LINK} label="QR" />);

    const xs = [...drawnModules()].map((module) => Number(module.split(",")[0]));
    expect(Math.min(...xs)).toBe(4);
  });
});
