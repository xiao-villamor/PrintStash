/** The guided server form exposes essential connection facts while preserving server options. */
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { InferenceEndpointForm } from "@/components/inference-endpoint-form";
import { renderApp } from "@/test-support/render";

describe("InferenceEndpointForm", () => {
  it("keeps server tuning optional in guided setup", async () => {
    renderApp(<InferenceEndpointForm compact onSaved={() => {}} />);
    expect(
      screen.getByRole("spinbutton", { name: "Model output size (from your server)" }),
    ).toBeVisible();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Model revision")).not.toBeInTheDocument();
    expect(screen.queryByText("Server options")).not.toBeInTheDocument();
  });

  it("keeps the remaining header's inputs after removing the one above it", async () => {
    const user = userEvent.setup();
    renderApp(<InferenceEndpointForm onSaved={() => {}} />);
    await user.click(screen.getByRole("checkbox", { name: "Replace saved headers" }));
    await user.click(screen.getByRole("button", { name: "Add header" }));
    await user.click(screen.getByRole("button", { name: "Add header" }));
    await user.type(screen.getByLabelText("Header name 2"), "X-Second");
    const secondName = screen.getByLabelText("Header name 2");

    await user.click(screen.getAllByRole("button", { name: "Remove" })[0]);

    expect(screen.getByLabelText("Header name 1")).toBe(secondName);
    expect(secondName).toHaveValue("X-Second");
  });
});
