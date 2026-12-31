/**
 * The add dialog offers every widget the account may place, filed by topic and
 * findable by name or purpose, marks the ones already on Home, and adds the
 * checked ones in the order it lists them.
 */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { HomeWidget } from "@/lib/api/home";
import { AddWidgetsModal } from "@/features/workshop-home/add-widgets-modal";
import { renderApp } from "@/test-support/render";

function open({ admin, placed = [] }: { admin: boolean; placed?: HomeWidget[] }) {
  const onAdd = vi.fn<(widgets: HomeWidget[]) => void>();
  const onClose = vi.fn<() => void>();
  renderApp(<AddWidgetsModal open admin={admin} placed={placed} onClose={onClose} onAdd={onAdd} />);
  return { dialog: screen.getByRole("dialog", { name: "Add widgets" }), onAdd, onClose };
}

describe("AddWidgetsModal", () => {
  it("files the widgets by topic", async () => {
    const { dialog } = open({ admin: true });

    expect(within(dialog).getByRole("checkbox", { name: "Recent models" })).toBeVisible();
    await userEvent.click(within(dialog).getByRole("button", { name: /^Workshop/ }));

    for (const name of ["Clock", "Storage", "System load"]) {
      expect(within(dialog).getByRole("checkbox", { name })).toBeVisible();
    }
    expect(within(dialog).queryByRole("checkbox", { name: "Recent models" })).toBeNull();
  });

  it("leaves out the administrator widgets for a member", async () => {
    const { dialog } = open({ admin: false });

    await userEvent.click(within(dialog).getByRole("button", { name: /^Workshop/ }));

    expect(within(dialog).getByRole("checkbox", { name: "Clock" })).toBeVisible();
    expect(within(dialog).queryByRole("checkbox", { name: "System load" })).toBeNull();
    expect(within(dialog).queryByRole("checkbox", { name: "Storage" })).toBeNull();
    expect(within(dialog).getByRole("button", { name: /^Workshop/ })).toHaveTextContent("1");
  });

  it("finds a widget by what it shows, across topics", async () => {
    const { dialog } = open({ admin: true });

    await userEvent.type(within(dialog).getByRole("searchbox"), "memory");

    expect(
      within(dialog)
        .getAllByRole("checkbox")
        .map((box) => box.getAttribute("aria-label")),
    ).toEqual(["System load"]);
  });

  it("marks a widget already on Home as placed", () => {
    const { dialog } = open({ admin: true, placed: ["recent_models"] });

    const placed = within(dialog).getByRole("checkbox", { name: "Recent models" });
    expect(placed).toBeChecked();
    expect(placed).toBeDisabled();
    expect(placed).toHaveAccessibleDescription(/On Home\.$/);
  });

  it("adds the checked widgets in the order it lists them", async () => {
    const { dialog, onAdd, onClose } = open({ admin: true });
    const add = within(dialog).getByRole("button", { name: "Add widget" });
    expect(add).toBeDisabled();

    await userEvent.click(within(dialog).getByRole("button", { name: /^Workshop/ }));
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "System load" }));
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Clock" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Add 2 widgets" }));

    expect(onAdd).toHaveBeenCalledWith(["clock", "system_load"]);
    expect(onClose).toHaveBeenCalled();
  });
});
