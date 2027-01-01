/** A plan palette adds reversible, keyboard-accessible color filtering to the original native viewer. */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { GcodeViewer } from "@/components/gcode-viewer";
import type { getDerivedText } from "@/lib/api/request";
import { parseGcode } from "@/lib/gcode";
import type { parseGcodeInWorker } from "@/lib/gcode-worker-client";
import { TEST_HEIGHT_RAMP } from "@/test-support/toolpath";

const palette = ["#DE1122", "#118822", "#AA3212", "#5112FF"];
const input =
  "M83\nG1 Z0.2\n; FEATURE: Outer wall\nT0\nG1 X10 E1\n; FEATURE: Inner wall\nT2\nG1 Y10 E1\n";
const radio = (name: string) => screen.getByRole("radio", { name });
const button = (name: string) => screen.getByRole("button", { name });
function TestCanvas() {
  return <div />;
}

function preview(colors: string[] = palette, gcode = input) {
  const user = userEvent.setup();
  const fetcher = vi.fn<typeof getDerivedText>().mockResolvedValue({ ready: true, text: gcode });
  const parser = vi
    .fn<typeof parseGcodeInWorker>()
    .mockImplementation(async (text, _signal, _worker, track) =>
      parseGcode(text, TEST_HEIGHT_RAMP, undefined, track),
    );
  const viewer = (filamentColors: string[], url = "/result") => (
    <GcodeViewer
      privateEventsEnabled={false}
      canvasRenderer={TestCanvas}
      url={url}
      filamentColors={filamentColors}
      toolpathParser={parser}
      toolpathFetcher={fetcher}
    />
  );
  const app = render(viewer(colors));
  return {
    user,
    parser,
    fetcher,
    update: (next: string[], url?: string) => app.rerender(viewer(next, url)),
  };
}

describe("Toolpath filament legend", () => {
  it("opens a toolpath with the assigned filament colors", async () => {
    preview();
    expect(await screen.findByRole("radio", { name: "Filaments" })).toBeChecked();
    expect(button("Filament 1")).toHaveTextContent("#DE1122");
    expect(button("Filament 3")).toHaveTextContent("#AA3212");
    expect(button("Filament 3")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "Filament 2" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Filament 4" })).toBeNull();
  });
  it("isolates a filament from the keyboard", async () => {
    const { user } = preview();
    const slot = await screen.findByRole("button", { name: "Filament 3" });
    slot.focus();
    await user.keyboard(" ");
    expect(slot).toHaveAttribute("aria-pressed", "false");
    expect(button("Filament 1")).toHaveAttribute("aria-pressed", "true");
    await user.click(button("Show all"));
    expect(slot).toHaveAttribute("aria-pressed", "true");
  });
  it("switches to feature colors without reparsing", async () => {
    const { user, parser, fetcher } = preview();
    await user.click(await screen.findByRole("radio", { name: "Features" }));
    expect(radio("Features")).toBeChecked();
    await user.click(button("Outer wall"));
    expect(button("Outer wall")).toHaveAttribute("aria-pressed", "false");
    await user.click(radio("Filaments"));
    expect(button("Filament 1")).toHaveAttribute("aria-pressed", "true");
    expect(parser).toHaveBeenCalledTimes(1);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("updates assigned colors without reopening the preview", async () => {
    const { parser, fetcher, update } = preview();
    await screen.findByRole("radio", { name: "Filaments" });
    update([...palette]);
    update(["#000000", "#FF0000", "#AA0000"]);
    expect(button("Filament 1")).toHaveTextContent("#000000");
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(parser).toHaveBeenCalledTimes(1);
  });
  it("keeps the original controls for single-color slices", async () => {
    const { parser } = preview(["#112233"]);
    await screen.findByRole("button", { name: "Outer wall" });
    expect(screen.queryByRole("radiogroup", { name: "Color" })).toBeNull();
    expect(parser.mock.calls[0][3]).toBeUndefined();
  });
  it("ignores unsafe or incomplete palette values", async () => {
    const { update } = preview(["#111111", "#222222"]);
    await screen.findByRole("button", { name: "Outer wall" });
    for (const colors of [
      ["#111111", "#222222"],
      [...palette, "#111111"],
      ["url(unsafe)", "#FF0000", "#AAAAAA"],
    ]) {
      update(colors);
      await screen.findByRole("button", { name: "Outer wall" });
      expect(screen.queryByRole("radio", { name: "Filaments" })).toBeNull();
      expect(screen.queryByText("url(unsafe)")).toBeNull();
    }
  });
  it("preserves height coloring for unmarked toolpaths", async () => {
    const { user } = preview(palette, "M83\nG1 Z0.2\nT1\nG1 X10 E1\nT2\nG1 Y10 E1");
    await user.click(await screen.findByRole("radio", { name: "Layers" }));
    expect(screen.queryByRole("button", { name: "Filament 2" })).toBeNull();
    expect(radio("Layers")).toBeChecked();
    expect(screen.getByRole("slider", { name: "Current layer" })).toBeVisible();
  });
  it("resets hidden filaments for a new slice", async () => {
    const { user, update } = preview();
    await user.click(await screen.findByRole("button", { name: "Filament 1" }));
    expect(button("Filament 1")).toHaveAttribute("aria-pressed", "false");
    update(palette, "/another");
    expect(await screen.findByRole("button", { name: "Filament 1" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});
