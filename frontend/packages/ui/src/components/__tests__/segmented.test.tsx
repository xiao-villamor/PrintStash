/** A segmented choice shows one selected option and reports the one picked. */
import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Segmented } from "../segmented";

const options = [
  { value: "one", label: "One" },
  { value: "two", label: "Two" },
] as const;

describe("Segmented", () => {
  it("moves the selection to the option picked", async () => {
    function Choice() {
      const [value, setValue] = useState<"one" | "two">("one");
      return <Segmented label="Angles" value={value} options={options} onChange={setValue} />;
    }
    render(<Choice />);
    expect(screen.getByRole("radiogroup", { name: "Angles" })).toBeVisible();
    await userEvent.click(screen.getByRole("radio", { name: "Two" }));
    expect(screen.getByRole("radio", { name: "Two" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "One" })).not.toBeChecked();
  });

  it("selects nothing while the value is unknown", () => {
    render(<Segmented label="Angles" value={undefined} options={options} onChange={() => {}} />);
    for (const option of screen.getAllByRole("radio")) expect(option).not.toBeChecked();
  });

  it("does not report a choice while disabled", async () => {
    const onChange = vi.fn<(value: "one" | "two") => void>();
    render(
      <Segmented label="Angles" value="one" options={options} disabled fill onChange={onChange} />,
    );
    await userEvent.click(screen.getByRole("radio", { name: "Two" }));
    expect(onChange).not.toHaveBeenCalled();
  });
});
