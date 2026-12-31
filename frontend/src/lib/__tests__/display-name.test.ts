/** Account display names keep useful identifiers and initials readable. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { displayModelName } from "@/lib/display-name";

describe("displayModelName", () => {
  it("shows file-stem separators as single spaces", () => {
    expect(displayModelName("skadis_container__60-65-90")).toBe("skadis container 60-65-90");
  });
  it.each(["A+B", "PLA+ holder", "100% infill", "Shoe+Rack", "Two  spaces", "a%20b"])(
    "keeps the literal characters of %j",
    (name) => {
      expect(displayModelName(name)).toBe(name);
    },
  );
  it("keeps a name made only of separators rather than showing nothing", () => {
    expect(displayModelName("__")).toBe("__");
  });
});
