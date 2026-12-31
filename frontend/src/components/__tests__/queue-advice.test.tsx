/** Queue advice warns about a combination that has failed before. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { QueueHistoryAdvice } from "@/components/queue-advice";
import { renderApp } from "@/test-support/render";

describe("QueueHistoryAdvice", () => {
  it("counts the failed prints of the combination", () => {
    renderApp(<QueueHistoryAdvice risk={{ failed: 3, completed: 1 }} printerId={4} />);

    expect(screen.getByText("3 of 4 previous prints failed with this combination.")).toBeVisible();
    expect(screen.getByRole("link", { name: "View print history" })).toHaveAttribute(
      "href",
      "/printers/4?tab=jobs",
    );
  });

  it("says nothing without a risk", () => {
    renderApp(<QueueHistoryAdvice risk={null} printerId={4} />);

    expect(screen.queryByRole("status")).toBeNull();
  });
});
