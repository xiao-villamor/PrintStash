/*
 * The one load-failure block: announced as an alert, with Retry in a fixed place
 * and never offered when there is nothing to retry.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ErrorState } from "../error-state";

describe("ErrorState", () => {
  it("announces the failure with Retry in the same place every time", () => {
    const retry = vi.fn<() => void>();
    render(<ErrorState message="Could not load." onRetry={retry} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load.");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("omits Retry when there is nothing to retry", () => {
    render(<ErrorState message="Wrong password." />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("names a block alert by its heading", () => {
    render(<ErrorState layout="block" title="Library unavailable" message="Try again shortly." />);
    expect(screen.getByRole("alert", { name: "Library unavailable" })).toHaveTextContent(
      "Try again shortly.",
    );
  });

  it("keeps a pending retry disabled", () => {
    const retry = vi.fn<() => void>();
    render(
      <ErrorState
        layout="block"
        message="Could not load."
        onRetry={retry}
        primaryRetry
        retrying
        retryLabel="Reload Library"
      />,
    );
    const button = screen.getByRole("button", { name: "Reload Library" });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(retry).not.toHaveBeenCalled();
  });

  it("exposes a recovery link alongside Retry", () => {
    render(
      <ErrorState
        message="Could not load."
        actions={<a href="/">Back to Library</a>}
        onRetry={() => {}}
      />,
    );
    expect(screen.getByRole("alert")).toContainElement(
      screen.getByRole("link", { name: "Back to Library" }),
    );
  });
});
