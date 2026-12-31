/*
 * The button primitive every action in the product is built from.
 *
 * Two things here are contracts rather than styling. `asChild` swaps the rendered
 * element for the caller's own — that is how a link gets button styling — and a
 * regression turns every styled link back into a nested `<button><a>`, which is
 * invalid HTML and unreachable by keyboard. `loading` must disable the button, not
 * merely draw a spinner: a submit that stays clickable while its request is in
 * flight is a double-submit.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import { createRef } from "react";
import { describe, expect, it, vi } from "vitest";

import { Button } from "../button";

describe("Button", () => {
  it("calls its click handler", () => {
    const onClick = vi.fn<() => void>();
    render(<Button onClick={onClick}>Save</Button>);

    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("forwards its ref to the underlying button", () => {
    const ref = createRef<HTMLButtonElement>();

    render(<Button ref={ref}>Save</Button>);

    expect(ref.current).toBe(screen.getByRole("button", { name: "Save" }));
  });

  it("renders the caller's own element under asChild", () => {
    render(
      <Button asChild>
        <a href="/models">Browse</a>
      </Button>,
    );

    const link = screen.getByRole("link", { name: "Browse" });
    expect(link).toHaveClass("bg-primary");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("disables itself while loading", () => {
    render(<Button loading>Save</Button>);

    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("stays disabled when the caller disables it", () => {
    render(<Button disabled>Save</Button>);

    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });
});
