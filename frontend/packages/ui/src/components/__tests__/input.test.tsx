/*
 * The text field behind every form in the product.
 *
 * It is a thin wrapper; the one contract worth pinning is that its ref points at
 * the real `<input>`, because forms focus the first invalid field imperatively.
 */

import { render, screen } from "@testing-library/react";
import { createRef } from "react";
import { describe, expect, it } from "vitest";

import { Input } from "../input";

describe("Input", () => {
  it("forwards its ref to the underlying input", () => {
    const ref = createRef<HTMLInputElement>();

    render(<Input ref={ref} aria-label="Model name" />);

    expect(ref.current).toBe(screen.getByLabelText("Model name"));
  });
});
