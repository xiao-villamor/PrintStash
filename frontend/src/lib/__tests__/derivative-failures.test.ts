/** Project readers distinguish malformed input from analysis resource limits. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { derivativeFailureCause } from "../derivative-failures";

describe("derivativeFailureCause", () => {
  it.each(["project_profile_malformed", "plate_layout_malformed"])(
    "blames the file for %s",
    (reason) => {
      expect(derivativeFailureCause(reason)).toBe("file");
    },
  );
  it.each(["project_profile_limits", "plate_layout_limits"])(
    "blames the file's size for %s",
    (reason) => {
      expect(derivativeFailureCause(reason)).toBe("too_large");
    },
  );
});
