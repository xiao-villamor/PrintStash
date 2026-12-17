/** A folded interval still opens on the actual day of the failed print. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { renderApp } from "@/test-support/render";
import { DayStrip } from "../fleet-marks";

describe("DayStrip", () => {
  it("steps through individual dates in a folded failure interval", async () => {
    const days = Array.from({ length: 32 }, (_, index) =>
      new Date(Date.UTC(2026, 0, index + 1)).toISOString().slice(0, 10),
    );
    const values = days.map((_, i) => (i === 1 ? 0.5 : i === 0 ? 1 : null));
    const user = userEvent.setup();
    renderApp(<DayStrip values={values} days={days} name="Voron" />);
    const trigger = screen.getByRole("button", {
      name: "Voron: failures on 1 of 2 days with prints",
    });
    await user.click(within(trigger).getByTitle(/Jan 1 – Jan 2: at least one print failed/));
    const dialog = within(screen.getByRole("dialog", { name: "Days with failures" }));
    expect(dialog.getByRole("status")).toHaveTextContent("Jan 2, 2026: at least one print failed");
    await user.click(dialog.getByRole("button", { name: "Previous" }));
    expect(dialog.getByRole("status")).toHaveTextContent("Jan 1, 2026: every print succeeded");
    await user.keyboard("{Escape}");
    expect(trigger).toHaveFocus();
  });
});
