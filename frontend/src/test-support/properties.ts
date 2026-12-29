import { assert, type Property } from "fast-check";

/**
 * Fail with the smallest counterexample when *property* does not hold.
 *
 * Every run tries new cases, except in CI: there the cases are always the same, so a
 * pull request only fails for a case its own change broke.
 */
export function holds<Cases>(property: Property<Cases>): Promise<void> {
  return assert(property, process.env.CI ? { seed: 1 } : {});
}
