/** Queue advice warns about a failing combination and marks a corrected estimate. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { QueueCorrectedEstimate, QueueHistoryAdvice } from "@/components/queue-advice";
import { formatDuration } from "@/lib/format";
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

describe("QueueCorrectedEstimate", () => {
  it("labels the corrected duration", () => {
    renderApp(
      <p>
        <QueueCorrectedEstimate
          estimate={{ slicer_seconds: 3600, corrected_seconds: 4500, factor: 1.25 }}
        />
      </p>,
    );

    expect(screen.getByText("(corrected)").parentElement).toHaveTextContent(
      `${formatDuration(4500)} (corrected)`,
    );
  });
});
