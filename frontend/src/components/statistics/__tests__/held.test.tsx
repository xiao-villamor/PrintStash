/** A new range keeps the last reading on screen, whole, until the next one can replace it. */
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Held } from "@/components/statistics/held";

function reading(waiting: boolean, text: string, scope = "all") {
  return (
    <Held key={scope} waiting={waiting} placeholder={<p>Loading</p>}>
      {() => <p>{text}</p>}
    </Held>
  );
}

describe("Held", () => {
  it("shows the placeholder on the first read", () => {
    render(reading(true, "30 days"));
    expect(screen.getByText("Loading")).toBeVisible();
  });

  it("keeps the last reading marked busy while the next one loads", () => {
    const { rerender } = render(reading(false, "30 days"));
    rerender(reading(true, "90 days"));
    expect(screen.getByText("30 days").parentElement).toHaveAttribute("aria-busy", "true");
  });

  it("replaces the reading once the next one arrives", () => {
    const { rerender } = render(reading(false, "30 days"));
    rerender(reading(true, "90 days"));
    rerender(reading(false, "90 days"));
    expect(screen.getByText("90 days").parentElement).not.toHaveAttribute("aria-busy");
  });

  it("never carries a reading into another scope", () => {
    const { rerender } = render(reading(false, "Voron", "voron"));
    rerender(reading(true, "Ender", "ender"));
    expect(screen.queryByText("Voron")).toBeNull();
  });
});
