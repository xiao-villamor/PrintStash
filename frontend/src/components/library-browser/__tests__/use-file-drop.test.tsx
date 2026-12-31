/** Files dropped on the Library open the dialog that keeps all of them. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { LibraryUpload } from "../use-library-upload";
import { useFileDrop } from "../use-file-drop";

type StartWithDrop = LibraryUpload["startWithDrop"];

function Library({ canUpload, onDrop }: { canUpload: boolean; onDrop: StartWithDrop }) {
  const { handlers } = useFileDrop(canUpload, onDrop);
  return (
    <div data-testid="library" {...handlers}>
      <div data-collection-path="brackets">Brackets</div>
    </div>
  );
}

function drop(names: string[], { canUpload = true, on = "library" } = {}) {
  const onDrop = vi.fn<StartWithDrop>();
  render(<Library canUpload={canUpload} onDrop={onDrop} />);
  fireEvent.drop(on === "library" ? screen.getByTestId("library") : screen.getByText(on), {
    dataTransfer: {
      types: ["Files"],
      items: [],
      files: names.map((name) => new File(["x"], name)),
    },
  });
  return onDrop;
}

describe("useFileDrop", () => {
  it.each([
    ["one Model file", ["a.stl"], "files", ["a.stl"]],
    ["one G-code", ["a.gcode"], "files", ["a.gcode"]],
    ["a Model file with its G-code", ["a.gcode", "a.stl"], "files", ["a.stl", "a.gcode"]],
    ["several Model files", ["a.stl", "b.stl"], "bulk", ["a.stl", "b.stl"]],
    ["several G-codes", ["a.gcode", "b.bgcode"], "bulk", ["a.gcode", "b.bgcode"]],
    [
      "one Model file with several G-codes",
      ["a.stl", "a.gcode", "b.gcode.3mf"],
      "bulk",
      ["a.stl", "a.gcode", "b.gcode.3mf"],
    ],
    [
      "several Model files with a G-code",
      ["a.stl", "b.stl", "a.gcode"],
      "bulk",
      ["a.stl", "b.stl", "a.gcode"],
    ],
    ["an archive", ["a.zip"], "zip", ["a.zip"]],
  ])("keeps every file of %s", async (_case, names, mode, kept) => {
    const onDrop = drop(names);

    await waitFor(() => expect(onDrop).toHaveBeenCalledOnce());
    const [dropped] = onDrop.mock.calls[0];
    expect(dropped.mode).toBe(mode);
    expect(dropped.files.map((file) => file.name)).toEqual(kept);
  });

  it("uploads into the folder under the pointer", async () => {
    const onDrop = drop(["a.gcode"], { on: "Brackets" });

    await waitFor(() => expect(onDrop).toHaveBeenCalledOnce());
    expect(onDrop.mock.calls[0][1]).toBe("brackets");
  });

  it.each([
    ["files nobody can import", ["notes.txt"], true],
    ["a reader who may not upload", ["a.gcode"], false],
  ])("opens nothing for %s", async (_case, names, canUpload) => {
    const onDrop = drop(names, { canUpload });

    await Promise.resolve();
    expect(onDrop).not.toHaveBeenCalled();
  });
});
