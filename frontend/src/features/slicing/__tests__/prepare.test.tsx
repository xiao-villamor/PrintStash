/** Object actions target the selected mesh and share Prepare's reversible plate edits. */
import { useState } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { formatMessage } from "@/lib/locale";
import { boxSoup } from "@/test-support/meshes";
import { sliceCatalog, sliceDefaults, sliceEngine, sliceProfile } from "@/test-support/slicing";
import type { SlicingEngine } from "@/types/slicing";
import { ObjectInspector } from "../object-inspector";
import { atPose, maxObjects, origin, type Piece } from "../placement";
import { activePlate, createBook } from "../plate-book";
import { editBook, type BookEdit } from "../plate-edits";
import { Prepare } from "../prepare";
import { usePartTools } from "../use-part-tools";
import { useWorkspaceShortcuts } from "../use-shortcuts";
import type { SliceText } from "../text";
import english from "../messages/en.json";

const text: SliceText = (key, values) => formatMessage("en", english[key], values);
const source = { name: "Panel.stl", positions: boxSoup([-12, -2, 0], [12, 2, 40]), file: null };
const panel = atPose(source, { ...origin, x: -30 });
const second = atPose(source, { ...origin, x: 30, scale: 80 });
const target = { printer_id: null, feed_id: null, filament_profile_id: null };
const capable: SlicingEngine = {
  ...sliceEngine,
  capabilities: ["object_settings", "modifiers", "support_paint"],
};

function Plate({
  items = [panel],
  disabled = false,
  engine = capable,
}: {
  items?: Piece[];
  disabled?: boolean;
  engine?: SlicingEngine;
}) {
  const [book, setBook] = useState(() => createBook([{ number: 1, items }], sliceDefaults, null));
  const parts = usePartTools(engine, sliceCatalog, sliceProfile, book, target, null);
  const edit = (action: BookEdit) => setBook(editBook(book, action));
  const { present, past, future } = activePlate(book).history;
  return (
    <>
      <Prepare
        plateNumber={book.selected}
        {...{ text, disabled, edit, parts }}
        bed={sliceProfile.bed}
        layout={present}
        undo={!!past.length}
        redo={!!future.length}
        issue={null}
        add={() => {}}
        transfer={null}
      />
      <ObjectInspector
        tools={parts}
        {...{ book, edit, text }}
        printerId={null}
        settings={sliceDefaults}
        profile={sliceProfile}
        catalog={sliceCatalog}
      />
    </>
  );
}

const plate = () => screen.getByRole("img", { name: "Interactive build plate" });
const button = (name: string) => screen.getByRole("button", { name });
const row = () => screen.getByRole("button", { name: /2 · Panel.stl/ });
const item = (name: string) => screen.getByRole("menuitem", { name });
function keyboard(node = plate()) {
  node.focus();
  fireEvent.keyDown(node, { key: "F10", shiftKey: true });
}
async function closed() {
  await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
}

function Workspace() {
  const [result, setResult] = useState("");
  useWorkspaceShortcuts(
    true,
    () => setResult("Submitted"),
    () => setResult("Downloaded"),
  );
  return result ? <output>{result}</output> : <Plate />;
}

async function afterClosingMenu(key: string, result: string) {
  const user = userEvent.setup();
  render(<Workspace />);
  keyboard();
  fireEvent.keyDown(plate(), { key, ctrlKey: true });
  expect(screen.queryByText(result)).toBeNull();
  await waitFor(() => expect(item("Center")).toHaveFocus());
  await user.keyboard("{Escape}");
  await closed();
  fireEvent.keyDown(plate(), { key, ctrlKey: true });
  return screen.getByText(result);
}

describe("Object menu focus", () => {
  it("returns focus to the plate when the selected row disappears", async () => {
    const user = userEvent.setup();
    render(<Plate items={[panel, second]} />);
    keyboard(row());
    await user.click(item("Remove from plate"));
    await closed();
    expect(plate()).toHaveFocus();
  });
  it("blocks the slice command during menu entry", async () => {
    expect(await afterClosingMenu("r", "Submitted")).toBeVisible();
  });
  it("blocks a G-code download during menu entry", async () => {
    expect(await afterClosingMenu("g", "Downloaded")).toBeVisible();
  });
});

describe("Object menu", () => {
  it("opens the selected object with the menu key", async () => {
    const user = userEvent.setup();
    render(<Plate />);
    plate().focus();
    expect(plate()).toHaveAttribute("aria-keyshortcuts", "Shift+F10");
    fireEvent.keyDown(plate(), { key: "ContextMenu" });
    expect(screen.getByRole("menu", { name: "Object 1 actions" })).toBeVisible();
    await waitFor(() => expect(item("Center")).toHaveFocus());
    await user.keyboard("{ArrowDown}");
    expect(item("Lay on face")).toHaveFocus();
    await user.keyboard("{Escape}");
    await closed();
    expect(plate()).toHaveFocus();
    expect(button("Undo")).toBeDisabled();
  });
  it("opens a pointed row without editing the plate", async () => {
    const user = userEvent.setup();
    render(<Plate items={[panel, second]} />);
    fireEvent.contextMenu(row(), { clientX: 92, clientY: 72 });
    const menu = screen.getByRole("menu", { name: "Object 2 actions" });
    expect(menu).toHaveStyle({ left: "92px", top: "72px" });
    expect(row()).toHaveAttribute("aria-pressed", "true");
    expect(button("Undo")).toBeDisabled();
    await user.click(button("Move"));
    await closed();
    expect(screen.getByLabelText("X position in mm")).toHaveValue(30);
  });
  it("centers the selected part with a reversible menu action", async () => {
    const user = userEvent.setup();
    render(<Plate items={[panel, second]} />);
    keyboard(row());
    await user.click(item("Center"));
    await user.click(button("Move"));
    const x = screen.getByLabelText("X position in mm");
    expect(x).toHaveValue(0);
    await user.click(button("Undo"));
    expect(x).toHaveValue(30);
    expect(button("Undo")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: /1 · Panel.stl/ }));
    expect(screen.getByLabelText("X position in mm")).toHaveValue(-30);
  });
  it("keeps shortcuts out of an open object menu", async () => {
    const user = userEvent.setup();
    render(<Plate items={[panel, second]} />);
    keyboard();
    await waitFor(() => expect(item("Center")).toHaveFocus());
    await user.keyboard("{Delete}{Control>}k{/Control}{ArrowRight}");
    expect(screen.getByRole("menu")).toBeVisible();
    expect(button("Undo")).toBeDisabled();
    expect(row()).toBeVisible();
  });
  it("creates an independently removable copy from the menu", async () => {
    const user = userEvent.setup();
    render(<Plate />);
    keyboard();
    expect(item("Remove from plate")).toBeDisabled();
    await user.click(item("Duplicate"));
    expect(row()).toHaveAttribute("aria-pressed", "true");
    keyboard();
    await user.click(item("Remove from plate"));
    expect(screen.queryByRole("group", { name: "Objects on plate" })).toBeNull();
    await user.click(button("Undo"));
    expect(row()).toHaveAttribute("aria-pressed", "true");
  });
  it("respects both object limits in the menu", () => {
    const extra = { ...source, file: new File(["part"], "Panel.stl") };
    const pieces = Array.from({ length: maxObjects - 1 }, () => atPose(extra, origin));
    render(<Plate items={[panel, ...pieces]} />);
    keyboard();
    expect(item("Remove from plate")).toBeDisabled();
    expect(item("Duplicate")).toBeDisabled();
  });
  it("picks a face from the menu without toggling out of the tool", async () => {
    const user = userEvent.setup();
    render(<Plate />);
    for (let i = 0; i < 2; i++) {
      keyboard();
      await user.click(item("Lay on face"));
      expect(button("Lay on face")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByText("Click the face to place on the plate.")).toBeVisible();
    }
  });
  it("reuses automatic orientation from the object menu", async () => {
    const user = userEvent.setup();
    render(<Plate />);
    keyboard();
    await user.click(item("Auto orient"));
    expect(screen.getByText(/× 4\.0 mm$/)).toBeVisible();
    await user.click(button("Undo"));
    expect(screen.getByText(/× 40\.0 mm$/)).toBeVisible();
  });
  it("resets the selected object from its menu", async () => {
    const user = userEvent.setup();
    render(<Plate items={[second]} />);
    keyboard();
    await user.click(item("Reset object"));
    expect(screen.getByText("100%")).toBeVisible();
    await user.click(button("Move"));
    expect(screen.getByLabelText("X position in mm")).toHaveValue(0);
  });
  it("offers object tools only on capable engines", async () => {
    const user = userEvent.setup();
    const view = render(<Plate engine={sliceEngine} />);
    keyboard();
    expect(within(screen.getByRole("menu")).queryByText("Object tools")).toBeNull();
    view.rerender(<Plate />);
    await user.click(item("Object tools"));
    expect(button("Object tools")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("tab", { name: "Object" })).toHaveAttribute("aria-selected", "true");
  });
  it("protects surface editing from object context actions", async () => {
    const user = userEvent.setup();
    render(<Plate items={[panel, second]} />);
    await user.click(button("Object tools"));
    for (const name of ["Paint", "Modifiers"]) {
      await user.click(screen.getByRole("tab", { name }));
      keyboard();
      fireEvent.contextMenu(row(), { clientX: 95, clientY: 87 });
      expect(screen.queryByRole("menu")).toBeNull();
      expect(row()).toHaveAttribute("aria-pressed", "false");
    }
    await user.click(button("Back to print settings"));
    keyboard();
    expect(screen.getByRole("menu")).toBeVisible();
  });
  it("dismisses stale object actions while locked", async () => {
    const view = render(<Plate />);
    keyboard();
    expect(screen.getByRole("menu")).toBeVisible();
    view.rerender(<Plate disabled />);
    await closed();
    keyboard();
    expect(screen.queryByRole("menu")).toBeNull();
    view.rerender(<Plate />);
    expect(screen.queryByRole("menu")).toBeNull();
    expect(button("Undo")).toBeDisabled();
  });
});
