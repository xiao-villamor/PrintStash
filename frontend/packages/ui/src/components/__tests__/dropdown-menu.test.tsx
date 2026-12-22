/*
 * The anchored panel behind every menu in the product — the model card's actions,
 * the printer picker, the account menu.
 *
 * It is a floating overlay built by hand, so it owns three contracts no rendered
 * snapshot would check. Outside dismiss has to distinguish a click on the page from
 * a click on the panel's own contents, or the menu closes the instant you try to use
 * it. Focus has to enter the panel on open and come back to the trigger on Escape,
 * or a keyboard user is dropped at the top of the document. And the roving arrow keys
 * are the only way to reach the items at all, since none of them is a tab stop.
 *
 * `role` is what varies: a `menu`/`listbox` manages focus for its items, a `dialog`
 * deliberately does not — its content owns its own focus. Both paths are exercised
 * here because the difference is a silent one-line branch.
 */

import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DURATION } from "../../lib/overlay";
import { DropdownMenu } from "../dropdown-menu";
import { Modal } from "../modal";

const TRIGGER = (
  <button type="button" data-menu-trigger>
    Actions
  </button>
);

function MenuItems() {
  return (
    <>
      <button type="button" role="menuitem">
        Rename
      </button>
      <button type="button" role="menuitem">
        Duplicate
      </button>
      <button type="button" role="menuitem">
        Delete
      </button>
    </>
  );
}

function PermissionLimitedItems() {
  return (
    <>
      <button type="button" role="menuitem" disabled>
        Rename
      </button>
      <button type="button" role="menuitem">
        Similar models
      </button>
      <button type="button" role="menuitem" disabled>
        New collection
      </button>
      <button type="button" role="menuitem" aria-disabled="true">
        Pending imports
      </button>
      <button type="button" role="menuitemcheckbox" aria-checked="false">
        Select
      </button>
      <button type="button" role="menuitem" aria-disabled="true">
        Delete
      </button>
    </>
  );
}

/** Open the panel and let the entrance frames run, as a browser would. */
function openMenu(ui: React.ReactElement) {
  const result = render(ui);
  act(() => {
    vi.advanceTimersToNextFrame();
    vi.advanceTimersToNextFrame();
  });
  return result;
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("DropdownMenu", () => {
  describe("mounting", () => {
    it("retains the last field options during exit", () => {
      const panel = (open: boolean, choice: string | null) => (
        <DropdownMenu open={open} onOpenChange={() => {}} trigger={TRIGGER} role="listbox" field>
          {choice && <button role="option">{choice}</button>}
        </DropdownMenu>
      );
      const { rerender } = openMenu(panel(true, "First collection"));
      rerender(panel(true, "Second collection"));
      expect(screen.getByRole("option", { name: "Second collection" })).toBeVisible();
      rerender(panel(false, null));
      expect(screen.getByRole("listbox", { hidden: true })).toHaveAttribute("inert");
      expect(screen.getByText("Second collection")).toBeInTheDocument();
      act(() => vi.advanceTimersByTime(DURATION.fast));
      expect(screen.queryByText("Second collection")).not.toBeInTheDocument();
    });

    it("renders an instant panel fully open before advancing frames", () => {
      render(
        <DropdownMenu open animate={false} onOpenChange={() => {}} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );
      expect(screen.getByRole("menu")).toHaveAttribute("data-state", "open");
    });

    it("removes an instant panel on close", () => {
      const panel = (open: boolean) => (
        <DropdownMenu open={open} animate={false} onOpenChange={() => {}} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>
      );
      const { rerender } = render(panel(true));
      rerender(panel(false));
      expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    });

    it("renders the trigger while the menu is closed", () => {
      render(
        <DropdownMenu
          open={false}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          trigger={TRIGGER}
        >
          <MenuItems />
        </DropdownMenu>,
      );

      expect(screen.getByRole("button", { name: "Actions" })).toBeInTheDocument();
      expect(screen.queryByRole("menu")).toBeNull();
    });

    it("renders its children under the requested role when open", () => {
      openMenu(
        <DropdownMenu
          open={true}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          role="listbox"
          trigger={TRIGGER}
        >
          <button type="button" role="option">
            Only
          </button>
        </DropdownMenu>,
      );

      expect(screen.getByRole("listbox")).toContainElement(
        screen.getByRole("option", { name: "Only" }),
      );
    });

    it("exposes the provided accessible dialog name", () => {
      openMenu(
        <DropdownMenu
          open
          onOpenChange={vi.fn<(open: boolean) => void>()}
          trigger={TRIGGER}
          role="dialog"
          aria-label="Tags"
        >
          <input aria-label="Search tags" />
        </DropdownMenu>,
      );

      expect(screen.getByRole("dialog", { name: "Tags" })).toContainElement(
        screen.getByRole("textbox", { name: "Search tags" }),
      );
    });

    it("reaches its open state once the entrance frames have run", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      expect(screen.getByRole("menu")).toHaveAttribute("data-state", "open");
    });

    it("keeps the exiting menu mounted without focusable items", () => {
      const { rerender } = openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      rerender(
        <DropdownMenu
          open={false}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          trigger={TRIGGER}
        >
          <MenuItems />
        </DropdownMenu>,
      );

      const menu = screen.getByRole("menu", { hidden: true });
      expect(menu).toHaveAttribute("data-state", "closed");
      expect(menu).toHaveAttribute("inert");
    });

    it("removes the panel once the exit transition ends", () => {
      const { rerender } = openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      rerender(
        <DropdownMenu
          open={false}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          trigger={TRIGGER}
        >
          <MenuItems />
        </DropdownMenu>,
      );
      act(() => {
        vi.advanceTimersByTime(DURATION.press);
      });

      expect(screen.queryByRole("menu", { hidden: true })).toBeNull();
    });

    it("anchors to the trigger's right edge by default", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      expect(screen.getByRole("menu")).toHaveClass("right-0", "origin-top-right");
    });

    it("anchors to the trigger's left edge when asked", () => {
      openMenu(
        <DropdownMenu
          open={true}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          align="start"
          trigger={TRIGGER}
        >
          <MenuItems />
        </DropdownMenu>,
      );

      expect(screen.getByRole("menu")).toHaveClass("left-0", "origin-top-left");
    });
  });

  describe("dismissal", () => {
    it("closes when a pointer goes down outside it", () => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      openMenu(
        <DropdownMenu open={true} onOpenChange={onOpenChange} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      fireEvent.pointerDown(document.body);

      expect(onOpenChange).toHaveBeenCalledWith(false);
    });

    it("stays open when a pointer goes down on its own contents", () => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      openMenu(
        <DropdownMenu open={true} onOpenChange={onOpenChange} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      fireEvent.pointerDown(screen.getByRole("menuitem", { name: "Rename" }));

      expect(onOpenChange).not.toHaveBeenCalled();
    });

    it("stays open under a dialog it opened", () => {
      // A confirmation portals to the document body, outside the panel's DOM.
      // Closing the panel would unmount the confirmation before its action runs.
      const onOpenChange = vi.fn<(open: boolean) => void>();
      const closeDialog = vi.fn<() => void>();
      openMenu(
        <DropdownMenu open={true} onOpenChange={onOpenChange} role="dialog" trigger={TRIGGER}>
          <Modal open onClose={closeDialog} title="Discard input?" closeLabel="Close">
            <button type="button">Discard</button>
          </Modal>
        </DropdownMenu>,
      );
      const confirm = screen.getByRole("button", { name: "Discard" });

      fireEvent.pointerDown(confirm);
      fireEvent.keyDown(confirm, { key: "Escape" });

      expect(onOpenChange).not.toHaveBeenCalled();
      expect(closeDialog).toHaveBeenCalledOnce();
      fireEvent.pointerDown(document.body);
      expect(onOpenChange).toHaveBeenCalledWith(false);
    });

    it("ignores outside pointers while it is closed", () => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      render(
        <DropdownMenu open={false} onOpenChange={onOpenChange} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      fireEvent.pointerDown(document.body);

      expect(onOpenChange).not.toHaveBeenCalled();
    });

    it("closes on Escape", () => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      openMenu(
        <DropdownMenu open={true} onOpenChange={onOpenChange} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });

      expect(onOpenChange).toHaveBeenCalledWith(false);
    });

    it("dismisses a menu with only disabled actions on Escape", () => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      openMenu(
        <DropdownMenu open={true} onOpenChange={onOpenChange} trigger={TRIGGER}>
          <button type="button" role="menuitem" disabled>
            Delete
          </button>
        </DropdownMenu>,
      );

      const menu = screen.getByRole("menu");
      expect(menu).toHaveFocus();
      fireEvent.keyDown(menu, { key: "Escape" });

      expect(onOpenChange).toHaveBeenCalledWith(false);
      expect(screen.getByRole("button", { name: "Actions" })).toHaveFocus();
    });

    it("lets Escape close a dialog opened from a closed menu's trigger", () => {
      const closeDialog = vi.fn<() => void>();
      const changeMenu = vi.fn<(open: boolean) => void>();
      openMenu(
        <DropdownMenu
          open={false}
          onOpenChange={changeMenu}
          trigger={
            <Modal open onClose={closeDialog} title="Print revision" closeLabel="Close">
              <button type="button">Printer options</button>
            </Modal>
          }
        >
          <MenuItems />
        </DropdownMenu>,
      );
      fireEvent.keyDown(screen.getByRole("button", { name: "Printer options" }), { key: "Escape" });
      expect(closeDialog).toHaveBeenCalledOnce();
      expect(changeMenu).not.toHaveBeenCalled();
    });

    it("returns a contextual menu to its captured opener", () => {
      const opener = createRef<HTMLButtonElement>();
      openMenu(
        <DropdownMenu
          open
          onOpenChange={() => {}}
          returnFocusRef={opener}
          trigger={
            <>
              <button data-menu-trigger>Other toolbar action</button>
              <button ref={opener}>Filters</button>
            </>
          }
        >
          <MenuItems />
        </DropdownMenu>,
      );
      fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
      expect(screen.getByRole("button", { name: "Filters" })).toHaveFocus();
    });

    it("returns focus to the trigger on Escape", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });

      expect(screen.getByRole("button", { name: "Actions" })).toHaveFocus();
    });
  });

  describe("keyboard navigation", () => {
    describe("submenu keyboard ownership", () => {
      function Submenu({ direction }: { direction: "ltr" | "rtl" }) {
        const [open, setOpen] = useState(false);
        return (
          <DropdownMenu
            submenu
            animate={false}
            open={open}
            onOpenChange={setOpen}
            trigger={
              <button type="button" data-menu-trigger>
                More choices
              </button>
            }
            className={direction}
          >
            <MenuItems />
          </DropdownMenu>
        );
      }

      beforeEach(() => {
        const original = window.getComputedStyle.bind(window);
        vi.spyOn(window, "getComputedStyle").mockImplementation((element) => {
          const style = original(element);
          style.direction = element.classList.contains("rtl") ? "rtl" : "ltr";
          return style;
        });
      });

      it.each([
        { direction: "ltr" as const, enter: "ArrowRight", back: "ArrowLeft" },
        { direction: "rtl" as const, enter: "ArrowLeft", back: "ArrowRight" },
      ])(
        "moves focus back to the trigger when closing a $direction submenu",
        ({ direction, enter, back }) => {
          const { getByRole } = openMenu(<Submenu direction={direction} />);
          const trigger = getByRole("button", { name: "More choices" });
          trigger.focus();
          fireEvent.keyDown(trigger, { key: enter });
          act(() => vi.advanceTimersToNextFrame());
          const first = getByRole("menuitem", { name: "Rename" });
          expect(first).toHaveFocus();

          fireEvent.keyDown(first, { key: back });

          expect(trigger).toHaveFocus();
          expect(screen.queryByRole("menu")).toBeNull();
        },
      );

      it("reenters an open submenu from its trigger", () => {
        openMenu(<Submenu direction="ltr" />);
        const trigger = screen.getByRole("button", { name: "More choices" });
        fireEvent.keyDown(trigger, { key: "ArrowRight" });
        const first = screen.getByRole("menuitem", { name: "Rename" });
        trigger.focus();

        fireEvent.keyDown(trigger, { key: "ArrowRight" });

        expect(first).toHaveFocus();
      });

      it("leaves Escape on a closed submenu trigger to its parent", () => {
        const parent = vi.fn<(key: string) => void>();
        openMenu(
          <div onKeyDown={(event) => parent(event.key)}>
            <Submenu direction="ltr" />
          </div>,
        );
        const trigger = screen.getByRole("button", { name: "More choices" });
        trigger.focus();

        const notCancelled = fireEvent.keyDown(trigger, { key: "Escape" });

        expect(notCancelled).toBe(true);
        expect(parent).toHaveBeenCalledWith("Escape");
        expect(screen.queryByRole("menu")).toBeNull();
      });

      it("leaves vertical navigation on an open submenu trigger to its parent", () => {
        openMenu(<Submenu direction="ltr" />);
        const trigger = screen.getByRole("button", { name: "More choices" });
        fireEvent.keyDown(trigger, { key: "ArrowRight" });
        trigger.focus();

        const handled = fireEvent.keyDown(trigger, { key: "ArrowDown" });

        expect(handled).toBe(true);
        expect(trigger).toHaveFocus();
      });
    });

    it("focuses the first item when it opens", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      expect(screen.getByRole("menuitem", { name: "Rename" })).toHaveFocus();
    });

    it("focuses the first enabled item when disabled actions precede it", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <PermissionLimitedItems />
        </DropdownMenu>,
      );

      expect(screen.getByRole("menuitem", { name: "Similar models" })).toHaveFocus();
    });

    it.each([
      {
        label: "ArrowDown",
        key: "ArrowDown",
        from: "Similar models",
        fromRole: "menuitem",
        to: "Select",
        toRole: "menuitemcheckbox",
      },
      {
        label: "ArrowUp",
        key: "ArrowUp",
        from: "Select",
        fromRole: "menuitemcheckbox",
        to: "Similar models",
        toRole: "menuitem",
      },
      {
        label: "Home",
        key: "Home",
        from: "Select",
        fromRole: "menuitemcheckbox",
        to: "Similar models",
        toRole: "menuitem",
      },
      {
        label: "End",
        key: "End",
        from: "Similar models",
        fromRole: "menuitem",
        to: "Select",
        toRole: "menuitemcheckbox",
      },
      {
        label: "ArrowDown wrapping",
        key: "ArrowDown",
        from: "Select",
        fromRole: "menuitemcheckbox",
        to: "Similar models",
        toRole: "menuitem",
      },
      {
        label: "ArrowUp wrapping",
        key: "ArrowUp",
        from: "Similar models",
        fromRole: "menuitem",
        to: "Select",
        toRole: "menuitemcheckbox",
      },
    ])("skips disabled actions with $label", ({ key, from, fromRole, to, toRole }) => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <PermissionLimitedItems />
        </DropdownMenu>,
      );
      screen.getByRole(fromRole, { name: from }).focus();

      fireEvent.keyDown(screen.getByRole("menu"), { key });

      expect(screen.getByRole(toRole, { name: to })).toHaveFocus();
    });

    it("leaves focus on the trigger when every action is disabled", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <button type="button" role="menuitem" disabled>
            Rename
          </button>
          <button type="button" role="menuitem" aria-disabled="true">
            Delete
          </button>
        </DropdownMenu>,
      );
      screen.getByRole("button", { name: "Actions" }).focus();

      const notCancelled = fireEvent.keyDown(screen.getByRole("button", { name: "Actions" }), {
        key: "ArrowDown",
      });

      expect(screen.getByRole("button", { name: "Actions" })).toHaveFocus();
      expect(notCancelled).toBe(true);
    });

    it("leaves focus alone for a dialog panel", () => {
      openMenu(
        <DropdownMenu
          open={true}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          role="dialog"
          trigger={TRIGGER}
        >
          <button type="button" role="menuitem">
            Rename
          </button>
        </DropdownMenu>,
      );

      expect(screen.getByRole("menuitem", { name: "Rename" })).not.toHaveFocus();
    });

    it("moves to the next item on ArrowDown", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowDown" });

      expect(screen.getByRole("menuitem", { name: "Duplicate" })).toHaveFocus();
    });

    it("wraps past the last item to the first", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );
      screen.getByRole("menuitem", { name: "Delete" }).focus();

      fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowDown" });

      expect(screen.getByRole("menuitem", { name: "Rename" })).toHaveFocus();
    });

    it("moves to the previous item on ArrowUp", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );
      screen.getByRole("menuitem", { name: "Duplicate" }).focus();

      fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowUp" });

      expect(screen.getByRole("menuitem", { name: "Rename" })).toHaveFocus();
    });

    it("wraps before the first item to the last", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowUp" });

      expect(screen.getByRole("menuitem", { name: "Delete" })).toHaveFocus();
    });

    it("jumps to the first item on Home", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );
      screen.getByRole("menuitem", { name: "Delete" }).focus();

      fireEvent.keyDown(screen.getByRole("menu"), { key: "Home" });

      expect(screen.getByRole("menuitem", { name: "Rename" })).toHaveFocus();
    });

    it("jumps to the last item on End", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      fireEvent.keyDown(screen.getByRole("menu"), { key: "End" });

      expect(screen.getByRole("menuitem", { name: "Delete" })).toHaveFocus();
    });

    it("keeps an arrow key from scrolling the page", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      const notCancelled = fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowDown" });

      expect(notCancelled).toBe(false);
    });

    it("leaves arrow keys to a dialog panel's own content", () => {
      openMenu(
        <DropdownMenu
          open={true}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          role="dialog"
          trigger={TRIGGER}
        >
          <MenuItems />
        </DropdownMenu>,
      );

      const notCancelled = fireEvent.keyDown(screen.getByRole("dialog"), { key: "ArrowDown" });

      expect(notCancelled).toBe(true);
    });

    it("lets keys on an open dialog's trigger reach its ancestors", () => {
      const parent = vi.fn<(key: string) => void>();
      openMenu(
        <div onKeyDown={(event) => parent(event.key)}>
          <DropdownMenu
            open={true}
            onOpenChange={vi.fn<(open: boolean) => void>()}
            role="dialog"
            trigger={TRIGGER}
          >
            <input aria-label="Filter" />
          </DropdownMenu>
        </div>,
      );

      fireEvent.keyDown(screen.getByRole("button", { name: "Actions" }), { key: "ArrowDown" });
      fireEvent.keyDown(screen.getByRole("textbox", { name: "Filter" }), { key: "ArrowDown" });

      // The panel keeps its own keys; the trigger sits in the page and does not.
      expect(parent.mock.calls).toEqual([["ArrowDown"]]);
    });

    it("leaves arrow keys alone when the menu has no items", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <p>Nothing here yet.</p>
        </DropdownMenu>,
      );

      const notCancelled = fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowDown" });

      expect(notCancelled).toBe(true);
    });

    it("leaves keys it does not own to the browser", () => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      openMenu(
        <DropdownMenu open={true} onOpenChange={onOpenChange} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );

      const notCancelled = fireEvent.keyDown(screen.getByRole("menu"), { key: "a" });

      expect(notCancelled).toBe(true);
      expect(onOpenChange).not.toHaveBeenCalled();
    });
  });
  describe.each(["menuitemcheckbox", "menuitemradio"] as const)("a %s item", (role) => {
    it("takes focus when the menu opens", () => {
      // A menu whose only items are toggles would otherwise open with focus
      // nowhere, and a keyboard user has nothing to arrow from.
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <button type="button" role={role} aria-checked="false">
            Favorites
          </button>
        </DropdownMenu>,
      );

      expect(screen.getByRole(role, { name: "Favorites" })).toHaveFocus();
    });

    it("joins the arrow-key rotation", () => {
      openMenu(
        <DropdownMenu open={true} onOpenChange={vi.fn<(open: boolean) => void>()} trigger={TRIGGER}>
          <button type="button" role="menuitem">
            Rename
          </button>
          <button type="button" role={role} aria-checked="false">
            Favorites
          </button>
        </DropdownMenu>,
      );

      fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowDown" });

      expect(screen.getByRole(role, { name: "Favorites" })).toHaveFocus();
    });
  });

  describe("a dialog nested inside the panel", () => {
    /** A dialog-role panel holding a real dialog, as the saved-views picker does. */
    function withNestedDialog() {
      return (
        <DropdownMenu
          open={true}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          role="dialog"
          trigger={TRIGGER}
        >
          <button type="button" role="menuitem">
            Saved views
          </button>
          <div role="dialog">
            <input aria-label="Find a saved view" />
          </div>
        </DropdownMenu>
      );
    }

    it("lets the nested dialog keep its own arrow keys", () => {
      // The picker types and navigates inside itself. If the panel also handled
      // the arrows it would move a roving focus behind the dialog, which the
      // user cannot see and did not ask for.
      openMenu(withNestedDialog());

      const stopped = !fireEvent.keyDown(screen.getByLabelText("Find a saved view"), {
        key: "ArrowDown",
      });

      expect(stopped).toBe(false);
    });

    it("leaves focus in the nested dialog", () => {
      openMenu(withNestedDialog());
      const search = screen.getByLabelText("Find a saved view");
      search.focus();

      fireEvent.keyDown(search, { key: "ArrowDown" });

      expect(search).toHaveFocus();
    });

    it("still closes the whole panel on Escape", () => {
      // Escape is the one key the panel keeps: a nested dialog that swallowed it
      // would leave the user with two layers and no way out of either.
      const onOpenChange = vi.fn<(open: boolean) => void>();
      openMenu(
        <DropdownMenu open={true} onOpenChange={onOpenChange} role="dialog" trigger={TRIGGER}>
          <div role="dialog">
            <input aria-label="Find a saved view" />
          </div>
        </DropdownMenu>,
      );

      fireEvent.keyDown(screen.getByLabelText("Find a saved view"), { key: "Escape" });

      expect(onOpenChange).toHaveBeenCalledWith(false);
    });

    it("ignores arrows aimed at a dialog panel with no dialog in it", () => {
      // `role="dialog"` on the panel is a hint about its contents, not a promise
      // that a `[role=dialog]` element exists — a panel of plain form fields is
      // the common case, and it must not crash reading one.
      openMenu(
        <DropdownMenu
          open={true}
          onOpenChange={vi.fn<(open: boolean) => void>()}
          role="dialog"
          trigger={TRIGGER}
        >
          <input aria-label="View name" />
        </DropdownMenu>,
      );

      const notCancelled = fireEvent.keyDown(screen.getByLabelText("View name"), {
        key: "ArrowDown",
      });

      expect(notCancelled).toBe(true);
    });
  });
});

describe("DropdownMenu portals", () => {
  function Picker({ roving = false }: { roving?: boolean }) {
    const [open, setOpen] = useState(true);
    const [chosen, setChosen] = useState(false);
    return (
      <>
        <DropdownMenu
          portal
          open={open}
          onOpenChange={setOpen}
          role="dialog"
          trigger={
            <button data-menu-trigger aria-expanded={open} onClick={() => setOpen(!open)}>
              Choose
            </button>
          }
        >
          <input aria-label="Find choice" />
          <button tabIndex={roving ? -1 : undefined} onClick={() => setChosen(true)}>
            {chosen ? "Selected choice" : "Select choice"}
          </button>
        </DropdownMenu>
        <button>Following control</button>
      </>
    );
  }

  it.each([
    { label: "display none", style: "display: none" },
    { label: "visibility hidden", style: "visibility: hidden" },
  ])("dismisses a portaled picker when its ancestor becomes $label on resize", ({ style }) => {
    const { container } = openMenu(<Picker />);
    container.setAttribute("style", style);

    fireEvent(window, new Event("resize"));
    act(() => vi.advanceTimersByTime(DURATION.press));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("keeps a zero-sized visible anchor open on resize", () => {
    openMenu(<Picker />);

    fireEvent(window, new Event("resize"));
    act(() => vi.advanceTimersByTime(DURATION.press));

    expect(screen.getByRole("dialog")).toBeVisible();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute("aria-expanded", "true");
  });

  it("keeps a portaled choice open during pointer selection", () => {
    openMenu(<Picker />);
    const choice = screen.getByRole("button", { name: "Select choice" });
    fireEvent.pointerDown(choice);
    fireEvent.click(choice);
    expect(screen.getByRole("button", { name: "Selected choice" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute("aria-expanded", "true");
  });

  it("dismisses a portaled picker after an outside pointer", () => {
    openMenu(<Picker />);
    fireEvent.pointerDown(screen.getByRole("button", { name: "Following control" }));
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("restores portaled trigger focus on Escape", () => {
    openMenu(<Picker />);
    screen.getByRole("textbox", { name: "Find choice" }).focus();
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Find choice" }), { key: "Escape" });
    expect(screen.getByRole("button", { name: "Choose" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("enters portaled fields from the trigger with Tab", async () => {
    vi.useRealTimers();
    const user = userEvent.setup();
    render(<Picker />);
    screen.getByRole("button", { name: "Choose" }).focus();
    await user.tab();
    expect(screen.getByRole("textbox", { name: "Find choice" })).toHaveFocus();
  });

  it("returns to the trigger with Shift Tab from the first portaled field", async () => {
    vi.useRealTimers();
    const user = userEvent.setup();
    render(<Picker />);
    screen.getByRole("textbox", { name: "Find choice" }).focus();
    await user.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Choose" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("moves between portaled fields with Tab while the picker stays open", async () => {
    vi.useRealTimers();
    const user = userEvent.setup();
    render(<Picker />);
    screen.getByRole("textbox", { name: "Find choice" }).focus();

    await user.tab();

    expect(screen.getByRole("button", { name: "Select choice" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute("aria-expanded", "true");
  });

  it("continues to the following control with Tab from the last portaled field", async () => {
    vi.useRealTimers();
    const user = userEvent.setup();
    render(<Picker />);
    screen.getByRole("button", { name: "Select choice" }).focus();
    await user.tab();
    expect(screen.getByRole("button", { name: "Following control" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("tabs past roving choices after the last portaled input", async () => {
    vi.useRealTimers();
    const user = userEvent.setup();
    render(<Picker roving />);
    screen.getByRole("textbox", { name: "Find choice" }).focus();
    await user.tab();
    expect(screen.getByRole("button", { name: "Following control" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  function NestedPickers() {
    const [open, setOpen] = useState(true);
    const [child, setChild] = useState(true);
    return (
      <DropdownMenu
        open={open}
        onOpenChange={setOpen}
        trigger={
          <button data-menu-trigger aria-expanded={open}>
            Parent
          </button>
        }
      >
        <DropdownMenu
          portal
          open={child}
          onOpenChange={setChild}
          role="dialog"
          trigger={
            <button role="menuitem" data-menu-trigger aria-expanded={child}>
              Child
            </button>
          }
        >
          <input aria-label="Nested choice" />
        </DropdownMenu>
      </DropdownMenu>
    );
  }

  it("keeps the parent open during nested portal interaction", () => {
    openMenu(<NestedPickers />);
    fireEvent.pointerDown(screen.getByRole("textbox", { name: "Nested choice" }));
    expect(screen.getByRole("button", { name: "Parent" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("menuitem", { name: "Child" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });

  it("dismisses the complete nested menu tree on an outside pointer", () => {
    openMenu(<NestedPickers />);
    fireEvent.pointerDown(document.body);
    expect(screen.getByRole("button", { name: "Parent" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByRole("menuitem", { name: "Child" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("leaves the parent open when Escape closes a nested portal", () => {
    openMenu(<NestedPickers />);
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Nested choice" }), { key: "Escape" });
    expect(screen.getByRole("menuitem", { name: "Child" })).toHaveFocus();
    expect(screen.getByRole("menuitem", { name: "Child" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByRole("button", { name: "Parent" })).toHaveAttribute("aria-expanded", "true");
  });

  it("leaves its enclosing modal open when Escape closes the picker", () => {
    function Form() {
      const [open, setOpen] = useState(true);
      return (
        <Modal open={open} onClose={() => setOpen(false)} title="Form" closeLabel="Close">
          <Picker />
        </Modal>
      );
    }
    openMenu(<Form />);
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Find choice" }), { key: "Escape" });
    expect(screen.getByRole("dialog", { name: "Form" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveFocus();
  });

  it("continues within the enclosing modal after the last portaled field", async () => {
    vi.useRealTimers();
    const user = userEvent.setup();
    render(
      <Modal open onClose={() => {}} title="Form" closeLabel="Close">
        <Picker />
      </Modal>,
    );
    screen.getByRole("button", { name: "Select choice" }).focus();
    await user.tab();
    expect(screen.getByRole("button", { name: "Following control" })).toHaveFocus();
  });

  it.each([
    { label: "hidden", attribute: "hidden", style: "" },
    { label: "inert", attribute: "inert", style: "" },
    { label: "display none", attribute: "", style: "display: none" },
    { label: "visibility hidden", attribute: "", style: "visibility: hidden" },
  ])("skips a $label control after a portaled picker", async ({ attribute, style }) => {
    vi.useRealTimers();
    const user = userEvent.setup();
    render(<Picker />);
    const following = screen.getByRole("button", { name: "Following control" });
    const hidden = document.createElement("button");
    hidden.textContent = "Unavailable control";
    if (attribute === "inert") hidden.inert = true;
    else if (attribute) hidden.setAttribute(attribute, "");
    if (style) hidden.setAttribute("style", style);
    following.before(hidden);

    screen.getByRole("button", { name: "Select choice" }).focus();
    await user.tab();

    expect(following).toHaveFocus();
    expect(screen.getByRole("button", { name: "Choose" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("wraps to the first modal control after its last picker field", async () => {
    vi.useRealTimers();
    const user = userEvent.setup();
    render(
      <Modal open onClose={() => {}} title="Form" closeLabel="Close">
        <DropdownMenu
          portal
          open
          onOpenChange={() => {}}
          role="dialog"
          trigger={<button data-menu-trigger>Last trigger</button>}
        >
          <input aria-label="Last field" />
        </DropdownMenu>
      </Modal>,
    );
    screen.getByRole("textbox", { name: "Last field" }).focus();

    await user.tab();

    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
  });

  it("leaves forward Tab to the browser after the last page control", () => {
    openMenu(
      <DropdownMenu
        portal
        open
        onOpenChange={() => {}}
        role="dialog"
        trigger={<button data-menu-trigger>Last trigger</button>}
      >
        <input aria-label="Last field" />
      </DropdownMenu>,
    );
    const last = screen.getByRole("textbox", { name: "Last field" });
    last.focus();

    const notCancelled = fireEvent.keyDown(last, { key: "Tab" });

    expect(notCancelled).toBe(true);
    expect(screen.getByRole("button", { name: "Last trigger" })).toHaveFocus();
  });

  it("skips an open nested picker's fields after the last page control", () => {
    openMenu(
      <DropdownMenu
        portal
        open
        onOpenChange={() => {}}
        role="dialog"
        trigger={<button data-menu-trigger>Last trigger</button>}
      >
        <DropdownMenu
          portal
          open
          onOpenChange={() => {}}
          role="dialog"
          trigger={<button data-menu-trigger>Nested trigger</button>}
        >
          <input aria-label="Nested field" />
        </DropdownMenu>
        <input aria-label="Last field" />
      </DropdownMenu>,
    );
    const last = screen.getByRole("textbox", { name: "Last field" });
    last.focus();

    const notCancelled = fireEvent.keyDown(last, { key: "Tab" });

    // The nested panel is portaled after the page; it closes with its parent
    // and must not catch focus on the way out.
    expect(notCancelled).toBe(true);
    expect(screen.getByRole("textbox", { name: "Nested field" })).not.toHaveFocus();
    expect(screen.getByRole("button", { name: "Last trigger" })).toHaveFocus();
  });

  it.each(["Tab", "ArrowDown"])("leaves $0 alone when the portal is closed", (key) => {
    render(
      <DropdownMenu portal open={false} onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );

    const notCancelled = fireEvent.keyDown(screen.getByRole("button", { name: "Actions" }), {
      key,
    });

    expect(notCancelled).toBe(true);
    expect(screen.queryByRole("menu")).toBeNull();
  });
});

describe("DropdownMenu viewport placement", () => {
  function panelGeometry(height: number, top: number) {
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(100, top, 120, 40),
    );
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(200);
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(height);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(height);
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(height);
    vi.stubGlobal("innerHeight", 500);
    vi.stubGlobal("innerWidth", 500);
  }

  it.each([
    { anchorLeft: 100, left: "228px", origin: "left top" },
    { anchorLeft: 350, left: "142px", origin: "right top" },
  ])("fits a submenu beside its trigger at x=$anchorLeft", ({ anchorLeft, left, origin }) => {
    panelGeometry(100, 450);
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(anchorLeft, 450, 120, 40),
    );
    openMenu(
      <DropdownMenu portal open submenu onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );
    expect(screen.getByRole("menu")).toHaveStyle({ left, top: "392px", transformOrigin: origin });
  });

  it("falls back to vertical placement when neither side fits a submenu", () => {
    panelGeometry(100, 200);
    vi.stubGlobal("innerWidth", 380);
    openMenu(
      <DropdownMenu portal open submenu onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );
    expect(screen.getByRole("menu")).toHaveStyle({ left: "20px", top: "248px" });
  });

  it("prefers the left side in right-to-left layouts when both sides fit", () => {
    panelGeometry(100, 200);
    vi.stubGlobal("innerWidth", 800);
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(300, 200, 120, 40),
    );
    const original = window.getComputedStyle.bind(window);
    vi.spyOn(window, "getComputedStyle").mockImplementation((element) => {
      const style = original(element);
      style.direction = "rtl";
      return style;
    });

    openMenu(
      <DropdownMenu portal open submenu onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );

    expect(screen.getByRole("menu")).toHaveStyle({ left: "92px", transformOrigin: "right top" });
  });

  it("realigns the submenu when its parent finishes moving without resizing", () => {
    panelGeometry(100, 200);
    openMenu(
      <div role="menu" aria-label="Workspace">
        <DropdownMenu
          portal
          open
          submenu
          aria-label="Choices"
          onOpenChange={() => {}}
          trigger={TRIGGER}
        >
          <MenuItems />
        </DropdownMenu>
      </div>,
    );
    const submenu = screen.getByRole("menu", { name: "Choices" });
    expect(submenu).toHaveStyle({ left: "228px" });
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(120, 200, 120, 40),
    );

    fireEvent.transitionEnd(screen.getByRole("menu", { name: "Workspace" }));

    expect(submenu).toHaveStyle({ left: "248px" });
  });

  it("anchors a contextual menu at the pointer position", () => {
    panelGeometry(100, 400);
    openMenu(
      <DropdownMenu
        portal
        open
        onOpenChange={() => {}}
        anchorPoint={{ x: 120, y: 150 }}
        trigger={TRIGGER}
      >
        <MenuItems />
      </DropdownMenu>,
    );
    expect(screen.getByRole("menu")).toHaveStyle({
      left: "120px",
      top: "150px",
      transformOrigin: "left top",
    });
  });

  it("positions menus when ResizeObserver is unavailable", () => {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, "ResizeObserver");
    Reflect.deleteProperty(globalThis, "ResizeObserver");
    try {
      panelGeometry(180, 400);
      openMenu(
        <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );
      expect(screen.getByRole("menu")).toHaveStyle({ top: "212px" });
      fireEvent(window, new Event("resize"));
      expect(screen.getByRole("menu")).toHaveStyle({ top: "212px" });
    } finally {
      if (descriptor) Object.defineProperty(globalThis, "ResizeObserver", descriptor);
    }
  });

  it("opens above a trigger when its contents do not fit below", () => {
    panelGeometry(180, 400);
    openMenu(
      <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );

    expect(screen.getByRole("menu")).toHaveStyle({ top: "212px", transformOrigin: "right bottom" });
  });

  it("scrolls oversized contents within the available space", () => {
    panelGeometry(800, 400);
    openMenu(
      <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );

    expect(screen.getByRole("menu")).toHaveStyle({
      top: "8px",
      maxHeight: "384px",
      overflowY: "auto",
    });
  });

  it("keeps a tall menu scrollable when its owner rerenders", () => {
    panelGeometry(800, 400);
    const menu = () => (
      <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>
    );
    const { rerender } = openMenu(menu());
    rerender(menu());
    const panel = screen.getByRole("menu");
    expect(panel).toHaveStyle({ maxHeight: "384px", overflowY: "auto" });

    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(100, 450, 120, 40),
    );
    fireEvent(window, new Event("resize"));
    expect(panel).toHaveStyle({ maxHeight: "434px", overflowY: "auto" });
  });

  it.each([-150, 610])("contains a submenu after its trigger scrolls to y=%i", (top) => {
    panelGeometry(190, top);
    vi.stubGlobal("innerWidth", 380);
    openMenu(
      <DropdownMenu portal open submenu onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );
    const panel = screen.getByRole("menu");
    const y = parseFloat(panel.style.top);
    expect(y).toBeGreaterThanOrEqual(8);
    expect(y + panel.offsetHeight).toBeLessThanOrEqual(window.innerHeight - 8);
    expect(parseFloat(panel.style.maxHeight)).toBeLessThanOrEqual(window.innerHeight - 16);
  });

  it("repositions after the anchor resizes", () => {
    const deliveries: Array<() => void> = [];
    class Observer implements ResizeObserver {
      constructor(callback: ResizeObserverCallback) {
        deliveries.push(() => callback([], this));
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal("ResizeObserver", Observer);
    panelGeometry(180, 400);
    const { unmount } = openMenu(
      <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(100, 40, 120, 40),
    );

    act(() => {
      deliveries.at(-1)!();
      deliveries.at(-1)!();
      vi.advanceTimersToNextFrame();
    });

    expect(screen.getByRole("menu")).toHaveStyle({ top: "88px", transformOrigin: "right top" });
    act(() => deliveries.at(-1)!());
    unmount();
    act(() => vi.advanceTimersToNextFrame());
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("repositions after an external anchor resizes", () => {
    const observed: Element[] = [];
    let deliver = () => {};
    class Observer implements ResizeObserver {
      constructor(callback: ResizeObserverCallback) {
        deliver = () => callback([], this);
      }
      observe(target: Element) {
        observed.push(target);
      }
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal("ResizeObserver", Observer);
    panelGeometry(180, 400);
    const anchor = document.createElement("button");
    document.body.append(anchor);
    openMenu(
      <DropdownMenu portal open anchorElement={anchor} onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(100, 40, 120, 40),
    );

    act(() => {
      deliver();
      vi.advanceTimersToNextFrame();
    });

    expect(observed).toContain(anchor);
    expect(screen.getByRole("menu")).toHaveStyle({ top: "88px" });
    anchor.remove();
  });

  it.each(["pointerUp", "pointerCancel"] as const)(
    "keeps the pressed target in place until %s",
    (release) => {
      panelGeometry(180, 400);
      openMenu(
        <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>,
      );
      const menu = screen.getByRole("menu");
      expect(menu).toHaveStyle({ top: "212px" });
      fireEvent.pointerDown(screen.getByRole("menuitem", { name: "Rename" }), {
        button: 0,
        pointerId: 7,
      });

      vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
        new DOMRect(100, 40, 120, 40),
      );
      fireEvent(window, new Event("resize"));
      fireEvent.pointerUp(document.body, { pointerId: 8 });
      act(() => vi.advanceTimersToNextFrame());
      expect(menu).toHaveStyle({ top: "212px" });

      fireEvent[release](document.body, { pointerId: 7 });
      act(() => vi.advanceTimersToNextFrame());
      expect(menu).toHaveStyle({ top: "88px" });
    },
  );

  it("keeps following the anchor while a secondary button is pressed", () => {
    panelGeometry(180, 400);
    openMenu(
      <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );
    const menu = screen.getByRole("menu");
    // Only a primary press can become a click on the item under it.
    fireEvent.pointerDown(screen.getByRole("menuitem", { name: "Rename" }), {
      button: 2,
      pointerId: 7,
    });

    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      new DOMRect(100, 40, 120, 40),
    );
    fireEvent(window, new Event("resize"));
    act(() => vi.advanceTimersToNextFrame());

    expect(menu).toHaveStyle({ top: "88px" });
  });

  it("follows the visual viewport while it scrolls", () => {
    class Viewport extends EventTarget {
      width = 300;
      height = 300;
      offsetLeft = 100;
      offsetTop = 100;
    }
    const viewport = new Viewport();
    vi.stubGlobal("visualViewport", viewport);
    panelGeometry(180, 40);
    openMenu(
      <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );

    expect(screen.getByRole("menu")).toHaveStyle({ left: "108px", top: "108px" });
    viewport.offsetLeft = 140;
    viewport.offsetTop = 120;
    act(() => viewport.dispatchEvent(new Event("scroll")));
    expect(screen.getByRole("menu")).toHaveStyle({ left: "148px", top: "128px" });
  });

  it("keeps the focused item visible when the menu loses height", () => {
    panelGeometry(180, 40);
    const reveal = vi.fn<typeof HTMLElement.prototype.scrollIntoView>();
    openMenu(
      <DropdownMenu portal open onOpenChange={() => {}} trigger={TRIGGER}>
        <MenuItems />
      </DropdownMenu>,
    );
    const item = screen.getByRole("menuitem", { name: "Delete" });
    item.scrollIntoView = reveal;
    act(() => item.focus());

    vi.spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockReturnValueOnce(180)
      .mockReturnValue(90);
    fireEvent(window, new Event("resize"));

    expect(reveal).toHaveBeenCalledWith({ block: "nearest", inline: "nearest" });
  });

  describe("as a bottom sheet", () => {
    function Sheet({ onOpenChange = () => {} }: { onOpenChange?: (open: boolean) => void }) {
      return (
        <DropdownMenu portal="bottom-sheet" open onOpenChange={onOpenChange} trigger={TRIGGER}>
          <MenuItems />
        </DropdownMenu>
      );
    }
    const frame = () => screen.getByRole("menu").parentElement!;

    it("ends above the bar that holds its trigger", () => {
      panelGeometry(180, 440);
      openMenu(<Sheet />);

      expect(frame()).toHaveStyle({ top: "0px", height: "440px" });
    });

    it("stays inside the visual viewport above an open keyboard", () => {
      const viewport = Object.assign(new EventTarget(), {
        width: 500,
        height: 220,
        offsetLeft: 0,
        offsetTop: 30,
      });
      vi.stubGlobal("visualViewport", viewport);
      panelGeometry(180, 440);
      openMenu(<Sheet />);

      expect(frame()).toHaveStyle({ top: "30px", height: "220px" });
    });

    it("keeps the focused item visible when rotation shortens the sheet", () => {
      panelGeometry(400, 440);
      const reveal = vi.fn<typeof HTMLElement.prototype.scrollIntoView>();
      openMenu(<Sheet />);
      const item = screen.getByRole("menuitem", { name: "Delete" });
      item.scrollIntoView = reveal;
      act(() => item.focus());

      panelGeometry(160, 200);
      fireEvent(window, new Event("resize"));

      expect(frame()).toHaveStyle({ height: "200px" });
      expect(reveal).toHaveBeenCalledWith({ block: "nearest", inline: "nearest" });
    });

    it("dismisses from the scrim with focus back on its trigger", () => {
      const onOpenChange = vi.fn<(open: boolean) => void>();
      openMenu(<Sheet onOpenChange={onOpenChange} />);

      fireEvent.click(frame().querySelector("[aria-hidden]")!);

      expect(onOpenChange).toHaveBeenCalledWith(false);
      expect(screen.getByRole("button", { name: "Actions" })).toHaveFocus();
    });
  });
});
