/** Names on the bed screen are for people, so the printer's file extension goes away. */
import { describe, expect, it } from "vitest";
import { printTitle } from "../view";

describe("printTitle", () => {
  it.each([
    ["Bracket.gcode", "Bracket"],
    ["Bracket.gcode.3mf", "Bracket"],
    ["Bracket v1.2.BGCODE", "Bracket v1.2"],
    ["Bracket v1.2", "Bracket v1.2"],
    [".gcode", ".gcode"],
  ])("shows %s as %s", (name, title) => {
    expect(printTitle(name)).toBe(title);
  });
});
