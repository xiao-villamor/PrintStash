/*
 * A word inside a mono reading keeps the text face, so "Unavailable" never
 * looks like a figure the printer measured.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MissingReading } from "../missing-reading";

describe("MissingReading", () => {
  it("sets its word in the text face, quieter than the figure around it", () => {
    render(
      <span className="font-mono text-2xl font-semibold">
        <MissingReading>Unavailable</MissingReading>
      </span>,
    );

    expect(screen.getByText("Unavailable")).toHaveClass(
      "font-sans",
      "font-medium",
      "text-muted-foreground",
    );
  });
});
