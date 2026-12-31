/*
 * The busy indicator inside buttons, panels, and the import queue.
 *
 * A spinner is pure motion, which means a sighted user learns "something is
 * happening" and a screen-reader user learns nothing at all — unless it carries a
 * status role and a label. Both are asserted here, along with the label being
 * injectable, because this package is locale-neutral and the consuming app owns
 * every user-visible string.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Spinner } from "../spinner";

describe("Spinner", () => {
  it("announces itself as a status with a default label", () => {
    render(<Spinner />);

    expect(screen.getByRole("status", { name: "Loading" })).toBeInTheDocument();
  });

  it("uses the label the application injected", () => {
    render(<Spinner label="Importing" />);

    expect(screen.getByRole("status", { name: "Importing" })).toBeInTheDocument();
  });
});
