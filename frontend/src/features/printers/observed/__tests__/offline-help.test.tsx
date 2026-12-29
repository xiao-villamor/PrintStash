/** A silent printer says since when, and leads its administrator to the reason. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { OfflineHelp } from "@/features/printers/observed";
import { aPrinter } from "@/test-support/factories";
import { renderApp } from "@/test-support/render";

describe("OfflineHelp", () => {
  it("leads an administrator to the reason", async () => {
    const openDiagnostics = vi.fn<() => void>();
    const never = aPrinter({ last_seen_at: null });
    renderApp(<OfflineHelp printer={never} openDiagnostics={openDiagnostics} />);
    expect(await screen.findByText("PrintStash has never reached this printer.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Why does it not connect?" }));
    expect(openDiagnostics).toHaveBeenCalledOnce();
  });

  it("says since when a known printer is silent", async () => {
    renderApp(<OfflineHelp printer={aPrinter({ last_seen_at: "2026-01-01T04:30:00Z" })} />);
    expect(await screen.findByText(/PrintStash last heard from this printer on/)).toBeVisible();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
