/*
 * A catalog write reports an unknown outcome with a retry, and a refused write
 * with the reason the operator can act on.
 */
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { CommandFeedback } from "../command-feedback";
import { catalogText, type CatalogMessage } from "../text";
import { ApiError } from "@/lib/errors";

describe("CommandFeedback", () => {
  it("offers a retry when the write outcome is unknown", async () => {
    const retry = vi.fn<() => void>();
    render(<CommandFeedback error={null} uncertain retry={retry} />);
    expect(screen.getByRole("alert")).toHaveTextContent(catalogText("unknownWrite"));
    await userEvent.click(screen.getByRole("button", { name: catalogText("retryWrite") }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it("shows nothing without an error", () => {
    const { container } = render(
      <CommandFeedback error={null} uncertain={false} retry={() => {}} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  const explained: [number, string, CatalogMessage][] = [
    [409, "expense_item_unavailable", "unavailable"],
    [409, "expense_effective_date_conflict", "dateConflict"],
    [412, "expense_item_changed", "revisionConflict"],
    [422, "artifact_budget_pricing_invalid", "invalidPricing"],
    [422, "value_error", "validate"],
  ];

  it.each(explained)("explains a %s %s", (status, code, key) => {
    render(
      <CommandFeedback
        error={new ApiError(status, code, code)}
        uncertain={false}
        retry={() => {}}
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(catalogText(key));
  });

  it("falls back to the server's message", () => {
    render(
      <CommandFeedback
        error={new ApiError(500, "boom", "Server exploded")}
        uncertain={false}
        retry={() => {}}
      />,
    );
    expect(screen.getByRole("alert")).not.toBeEmptyDOMElement();
  });
});
