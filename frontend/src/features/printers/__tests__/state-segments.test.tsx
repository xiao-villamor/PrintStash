/** The activity track reads one interval at a time, by pointer, touch or arrow keys. */
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StateSegments } from "../state-segments";
import type { StateInterval } from "../state-timeline";

const FROM = Date.UTC(2026, 2, 10, 0);
const HOUR = 3_600_000;
const at = (hours: number) => FROM + hours * HOUR;
const stamp = (hours: number) => new Date(at(hours)).toISOString();

describe("StateSegments", () => {
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(100, 0, 400, 36),
    );
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  /** Four hours: printing, then paused, then nothing recorded. */
  function track() {
    const intervals: StateInterval[] = [
      { printer_id: 1, state: "printing", starts_at: stamp(0), ends_at: stamp(1.5) },
      {
        printer_id: 1,
        state: "paused",
        starts_at: stamp(1.5),
        ends_at: "2026-03-10T01:31:30.500Z",
      },
    ];
    const { container } = render(
      <StateSegments
        name="Voron"
        intervals={intervals}
        from={at(0)}
        to={at(4)}
        ticks={[at(2)]}
        tz="UTC"
      />,
    );
    return {
      group: screen.getByRole("group", { name: /Voron/ }),
      segment: (state: string) => container.querySelector(`[data-state="${state}"]`)!,
      user: userEvent.setup(),
    };
  }

  it("steps through the intervals with the arrow keys", async () => {
    const { group, user } = track();

    await user.tab();
    expect(group).toHaveFocus();
    expect(screen.getByRole("tooltip")).toHaveTextContent(/^Printing1 hr 30 min/);
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("tooltip")).toHaveTextContent(/^Paused1 min 30\.5 sec/);
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByRole("tooltip")).toHaveTextContent(/^Printing/);
  });

  it("stays on the last interval at the end of the track", async () => {
    const { user } = track();

    await user.tab();
    await user.keyboard("{ArrowRight}{ArrowRight}{ArrowRight}{ArrowRight}");

    expect(screen.getByRole("tooltip")).toHaveTextContent(/^No data/);
  });

  it.each([
    { key: "{ArrowRight}", first: /^Printing/ },
    { key: "{ArrowLeft}", first: /^No data/ },
  ])("starts again from the near end when $key follows Escape", async ({ key, first }) => {
    const { user } = track();
    await user.tab();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.keyboard(key);

    expect(screen.getByRole("tooltip")).toHaveTextContent(first);
  });

  it("follows a mouse until it leaves the track", () => {
    const { group, segment } = track();

    fireEvent.pointerMove(segment("printing"), { pointerType: "mouse", clientX: 200 });
    expect(screen.getByRole("tooltip")).toHaveStyle({ left: "25%" });

    fireEvent.pointerLeave(group, { pointerType: "mouse" });
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("keeps a tapped reading after the finger lifts", () => {
    const { group, segment } = track();

    fireEvent.pointerMove(segment("missing"), { pointerType: "touch", clientX: 300 });
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.pointerUp(segment("missing"), { pointerType: "touch", button: 0, clientX: 300 });
    fireEvent.pointerLeave(group, { pointerType: "touch" });

    expect(screen.getByRole("tooltip")).toHaveTextContent(/^No data/);
    expect(group).toHaveAccessibleDescription(/^No data/);
  });

  it("clears the reading when focus leaves", async () => {
    const { user } = track();
    await user.tab();

    await user.tab();

    expect(screen.queryByRole("tooltip")).toBeNull();
  });
});
