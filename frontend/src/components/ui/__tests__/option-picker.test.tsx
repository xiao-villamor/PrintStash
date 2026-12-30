/** The option picker shows an option's state in the list and once it is chosen. */
import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { OptionPicker } from "../option-picker";

const printers = [
  { value: 1, label: "Bench", badge: <span>Ready</span> },
  { value: 2, label: "Attic", badge: <span>Offline</span> },
];

function Picker() {
  const [value, setValue] = useState<number | null>(null);
  return <OptionPicker label="Printer" options={printers} value={value} onChange={setValue} />;
}

describe("OptionPicker", () => {
  it("lists the state of every option", async () => {
    render(<Picker />);

    await userEvent.click(screen.getByRole("button", { name: "Printer" }));

    expect(screen.getByRole("option", { name: /^Bench/ })).toHaveTextContent("Ready");
    expect(screen.getByRole("option", { name: /^Attic/ })).toHaveTextContent("Offline");
  });

  it("keeps the state beside the chosen option", async () => {
    render(<Picker />);

    await userEvent.click(screen.getByRole("button", { name: "Printer" }));
    await userEvent.click(screen.getByRole("option", { name: /^Attic/ }));

    expect(screen.getByRole("button", { name: "Printer" })).toHaveTextContent("Offline");
  });
});
