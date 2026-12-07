/** Inline renaming confirms valid edits from the keyboard and leaves abandoned drafts unsaved. */
import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { InlineTitleEditor } from "@/components/inline-title-editor";
import { renderApp } from "@/test-support/render";

function EditableTitle({ write }: { write: (title: string) => Promise<void> }) {
  const [title, setTitle] = useState("Bracket");
  const [value, setValue] = useState(title);
  const [open, setOpen] = useState(false);
  return (
    <>
      <InlineTitleEditor
        title={title}
        fieldLabel="Model name"
        canEdit
        open={open}
        value={value}
        busy={false}
        onOpen={() => {
          setValue(title);
          setOpen(true);
        }}
        onCancel={() => setOpen(false)}
        onValueChange={setValue}
        onSave={async () => {
          await write(value.trim());
          setTitle(value.trim());
          setOpen(false);
        }}
      />
      <button type="button">Next action</button>
    </>
  );
}

async function startRename() {
  const user = userEvent.setup();
  const names: string[] = [];
  renderApp(<EditableTitle write={async (name) => void names.push(name)} />);
  const rename = screen.getByRole("button", { name: "Rename Bracket" });
  await user.click(rename);
  return { user, names, rename, input: screen.getByRole("textbox", { name: "Model name" }) };
}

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

  it("restores focus without saving after Escape", async () => {
    const { user, names, rename, input } = await startRename();
    await user.clear(input);
    await user.type(input, "Discard me");
    await user.keyboard("{Escape}");

    expect(screen.getByRole("heading", { name: "Bracket" })).toBeVisible();
    expect(rename).toHaveFocus();
    expect(names).toEqual([]);
  });

  it("saves a changed name on blur", async () => {
    const { user, names, input } = await startRename();
    await user.clear(input);
    await user.type(input, "Corner brace");
    await user.tab();

    expect(await screen.findByRole("heading", { name: "Corner brace" })).toBeVisible();
    expect(names).toEqual(["Corner brace"]);
  });

  it("closes an unchanged edit on blur without saving", async () => {
    const { user, names } = await startRename();
    await user.tab();

    expect(screen.getByRole("heading", { name: "Bracket" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Next action" })).toHaveFocus();
    expect(names).toEqual([]);
  });
});
