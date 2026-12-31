import type { MatcherFunction } from "@testing-library/react";

/**
 * Finds a reading drawn in parts, such as a number with a smaller unit: the
 * innermost element whose whole text is `text`.
 */
export function reading(text: string): MatcherFunction {
  return (_content, element) =>
    element?.textContent === text &&
    ![...element.children].some((child) => child.textContent === text);
}
