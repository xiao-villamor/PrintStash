/*
 * The in-place name editor never discards an empty name silently: Enter on a
 * blank value keeps the editor open and says what is missing.
 */
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { InlineTitleEditor } from "@/components/inline-title-editor";

function setup(value: string) {
  const onCancel = vi.fn<() => void>();
  const onSave = vi.fn<() => Promise<void>>(() => Promise.resolve());
  render(
    <InlineTitleEditor
      title="Benchy"
      fieldLabel="Model name"
      canEdit
      open
      value={value}
      busy={false}
      onOpen={() => {}}
      onCancel={onCancel}
      onValueChange={() => {}}
      onSave={onSave}
    />,
  );
  return { onCancel, onSave };
}

describe("InlineTitleEditor", () => {
  it("asks for a name when Enter finds it empty", async () => {
    const { onCancel, onSave } = setup("  ");

    await userEvent.type(screen.getByRole("textbox", { name: "Model name" }), "{Enter}");

    expect(screen.getByRole("alert")).toHaveTextContent("Enter a name.");
    expect(onCancel).not.toHaveBeenCalled();
    expect(onSave).not.toHaveBeenCalled();
  });

  it("saves a changed name", async () => {
    const { onSave } = setup("Benchy 2");

    await userEvent.type(screen.getByRole("textbox", { name: "Model name" }), "{Enter}");

    expect(onSave).toHaveBeenCalledOnce();
  });
});
