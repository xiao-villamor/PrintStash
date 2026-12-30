/** The currencies a workspace can pick: each has a code `Intl` knows and a label to read. */
import { describe, expect, it } from "vitest";

import { CURRENCY_OPTIONS } from "../currency";

describe("CURRENCY_OPTIONS", () => {
  it("ships a non-empty, well-formed picker shortlist", () => {
    expect(CURRENCY_OPTIONS.length).toBeGreaterThan(0);
    for (const option of CURRENCY_OPTIONS) {
      expect(option.code).toMatch(/^[A-Z]{3}$/);
      expect(option.label.length).toBeGreaterThan(0);
    }
  });
});
