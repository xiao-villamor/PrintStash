/** Build plate tabs show current object bounds without adding controls to the tab order. */
import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { formatMessage } from "@/lib/locale";
import { boxSoup } from "@/test-support/meshes";
import { sliceDefaults } from "@/test-support/slicing";
import english from "../messages/en.json";
import spanish from "../messages/es.json";
import { atPose, origin } from "../placement";
import { PlateBar } from "../plate-bar";
import { addPlate, createBook, type PlateBook } from "../plate-book";
import { editBook } from "../plate-edits";
import type { SliceText } from "../text";

const bed = { width: 200, depth: 100, height: 180 };
const source = { name: "Clip.stl", positions: boxSoup([-20, -10, -1], [20, 10, 1]), file: null };
const first = atPose(source, { ...origin, x: -50, y: 20 });
const second = atPose(source, { ...origin, x: 40, y: -20 });
const single = createBook([{ number: 1, items: [first, second] }], sliceDefaults, null);
const pair = addPlate(single, "new");
const text: SliceText = (key, values) => formatMessage("en", english[key], values);
const props = { text, bed, disabled: false, readOnly: false, onChange: () => {} };

function Interactive({ initial, text: words = text }: { initial: PlateBook; text?: SliceText }) {
  const [book, setBook] = useState(initial);
  return <PlateBar {...props} text={words} book={book} onChange={setBook} />;
}

function plan(name: string) {
  const button = screen.getByRole("tab", { name });
  const svg = button.querySelector("svg");
  expect(svg).toHaveAttribute("aria-hidden", "true");
  return svg!;
}

function bounds(svg: SVGSVGElement) {
  return Array.from(svg.querySelectorAll("g rect"), (rect) =>
    ["x", "y", "width", "height"].map((key) => Number(rect.getAttribute(key))),
  );
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("PlateBar", () => {
  it("keeps one plate as a plain label", async () => {
    const user = userEvent.setup();
    render(<Interactive initial={single} />);
    expect(screen.getByText("Plate 1").querySelector("svg")).toBeNull();
    expect(screen.queryByRole("tablist")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Add plate" }));
    expect(plan("Plate 1")).toBeVisible();
    expect(plan("Plate 2")).toBeVisible();
  });
  it("draws each footprint at its actual bed position", () => {
    render(<PlateBar {...props} book={pair} />);
    const firstPlan = plan("Plate 1");
    expect(firstPlan).toHaveAttribute("viewBox", "0 0 200 100");
    expect(Number(firstPlan.getAttribute("width")) / Number(firstPlan.getAttribute("height"))).toBe(
      2,
    );
    expect(bounds(firstPlan)).toEqual([
      [30, 20, 40, 20],
      [120, 60, 40, 20],
    ]);
    expect(bounds(plan("Plate 2"))).toEqual([[80, 40, 40, 20]]);
  });
  it("updates the miniature with committed transformations", () => {
    const view = render(<PlateBar {...props} book={pair} />);
    const previous = bounds(plan("Plate 1"));
    const moved = editBook(pair, {
      kind: "pose",
      pose: { ...origin, x: 10, y: 10, rz: 90, scale: 150 },
    });
    view.rerender(<PlateBar {...props} book={moved} />);
    const [footprint] = bounds(plan("Plate 2"));
    expect(footprint).toEqual([
      expect.closeTo(95),
      expect.closeTo(10),
      expect.closeTo(30),
      expect.closeTo(60),
    ]);
    expect(bounds(plan("Plate 1"))).toEqual(previous);
  });
  it("keeps small footprints legible inside a tall bed", () => {
    const tiny = editBook(pair, { kind: "pose", pose: { ...origin, scale: 5 } });
    render(<PlateBar {...props} bed={{ ...bed, width: 100, depth: 200 }} book={tiny} />);
    const svg = plan("Plate 2");
    expect(Number(svg.getAttribute("height")) / Number(svg.getAttribute("width"))).toBe(2);
    expect(svg).toHaveAttribute("overflow", "hidden");
    const [[x, y, width, height]] = bounds(svg);
    expect(x + width / 2).toBe(50);
    expect(y + height / 2).toBe(100);
    expect(
      (Math.min(width, height) * Number(svg.getAttribute("height"))) / 200,
    ).toBeGreaterThanOrEqual(2);
  });
  it("keeps plate names keyboard navigable", async () => {
    const user = userEvent.setup();
    render(
      <Interactive
        initial={pair}
        text={(key, values) => formatMessage("es", spanish[key], values)}
      />,
    );
    expect(plan("Placa 1")).toHaveAttribute("focusable", "false");
    await user.tab();
    expect(screen.getByRole("tab", { name: "Placa 2", selected: true })).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByRole("tab", { name: "Placa 1", selected: true })).toHaveFocus();
  });
  it("preserves overflow destinations with their miniatures", async () => {
    const user = userEvent.setup();
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(300);
    class Reflow implements ResizeObserver {
      private readonly callback: ResizeObserverCallback;
      constructor(callback: ResizeObserverCallback) {
        this.callback = callback;
      }
      observe() {
        this.callback([], this);
      }
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal("ResizeObserver", Reflow);
    const five = [3, 4, 5].reduce((book) => addPlate(book, "new"), pair);
    render(<Interactive initial={five} />);
    await user.click(screen.getByRole("button", { name: "Build plates" }));
    const menu = within(screen.getByRole("menu", { name: "Build plates" }));
    const plate = menu.getByRole("menuitemradio", { name: "Plate 1" });
    expect(plate.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    await user.click(plate);
    expect(screen.getByRole("tab", { name: "Plate 1", selected: true })).toHaveFocus();
  });
  it("leaves locked plates read-only", () => {
    render(<PlateBar {...props} book={pair} disabled />);
    const list = within(screen.getByRole("tablist", { name: "Build plates" }));
    expect(list.getAllByRole("tab")).toHaveLength(2);
    expect(list.getByRole("tab", { name: "Plate 1" })).toBeDisabled();
    expect(list.queryByRole("button")).toBeNull();
    expect(screen.getByRole("button", { name: "Plate options" })).toBeDisabled();
  });
});
