/*
 * Picking, renaming and saving filter views, from one control.
 *
 * The search exists because a real user accumulates dozens of views and the list
 * becomes unusable without it — so "searches a long list" is the shape under
 * test, not a nicety.
 *
 * The dirty-state row is the one with consequences. When the current filters no
 * longer match the selected view, the selector has to say so; showing the view as
 * cleanly active means the user hits "update" believing they are saving what they
 * see and instead overwrite it with something else, or navigates away thinking
 * their changes were stored.
 */

import "@testing-library/jest-dom/vitest";
import { describe, expect, it, vi } from "vitest";
import { act, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SavedViewSelector } from "@/components/saved-view-selector";
import type { ComponentProps } from "react";
import type { SavedViewRead } from "@/types";
import { setLocale } from "@/lib/locale";
import { useNavigationShell } from "@/lib/navigation-shell";
import { NavigationShellProvider } from "@/lib/navigation-shell-provider";

type SelectorProps = ComponentProps<typeof SavedViewSelector>;

function view(id: number, name: string): SavedViewRead {
  return {
    id,
    name,
    filters: { library_view: "all", direct: true, tag: [], favorites: false },
    destination: "library",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

/** One spy per selector callback, typed from the component's own props. */
function handlerSpies() {
  return {
    onSelect: vi.fn<SelectorProps["onSelect"]>(),
    onCreate: vi.fn<SelectorProps["onCreate"]>(),
    onUpdate: vi.fn<SelectorProps["onUpdate"]>(),
    onRename: vi.fn<SelectorProps["onRename"]>(),
    onDuplicate: vi.fn<SelectorProps["onDuplicate"]>(),
    onDelete: vi.fn<SelectorProps["onDelete"]>(),
  };
}

function RailRequest() {
  const { requestSavedViews } = useNavigationShell();
  return <button onClick={() => requestSavedViews()}>Open saved views from rail</button>;
}

function RailSelector() {
  return (
    <SavedViewSelector
      railTrigger
      views={[view(1, "Workshop")]}
      activeId={null}
      {...handlerSpies()}
    />
  );
}

describe("SavedViewSelector", () => {
  it("tells two views apart by the collection they look in", async () => {
    const user = userEvent.setup();
    const views = ["parts/alfa", "tools/alfa"].map((collection, index) => {
      const saved = view(index + 1, "Alfa");
      return { ...saved, filters: { ...saved.filters, collection, collection_id: index + 13 } };
    });
    const handlers = handlerSpies();
    render(<SavedViewSelector views={views} activeId={null} {...handlers} />);
    await user.click(screen.getByRole("button", { name: /Saved views/ }));

    await user.type(screen.getByRole("textbox", { name: "Find a saved view" }), "tools");
    await user.click(screen.getByRole("button", { name: /^Alfa/ }));

    expect(handlers.onSelect).toHaveBeenCalledWith(views[1]);
  });

  it("reorders open saved views when the app locale changes", async () => {
    setLocale("en");
    try {
      render(
        <SavedViewSelector
          views={[view(1, "中"), view(2, "北")]}
          activeId={null}
          {...handlerSpies()}
        />,
      );
      await userEvent.click(screen.getByRole("button", { name: /^Saved views/ }));
      expect(screen.getByRole("dialog")).toHaveTextContent(/中.*北/);

      act(() => setLocale("zh-CN"));

      expect(screen.getByRole("dialog")).toHaveTextContent(/北.*中/);
    } finally {
      act(() => setLocale("en"));
    }
  });
  it("opens the existing selector when the rail requests saved views", async () => {
    const user = userEvent.setup();
    render(
      <NavigationShellProvider>
        <RailRequest />
        <SavedViewSelector
          railTrigger
          views={[view(1, "Workshop")]}
          activeId={null}
          {...handlerSpies()}
        />
      </NavigationShellProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Open saved views from rail" }));

    expect(await screen.findByRole("dialog", { name: "Saved views" })).toBeVisible();
    expect(screen.getByText("Workshop")).toBeVisible();
  });

  it("returns focus to the released rail trigger on Escape", async () => {
    const user = userEvent.setup();
    render(
      <NavigationShellProvider>
        <RailSelector />
      </NavigationShellProvider>,
    );
    const trigger = screen.getByRole("button", { name: "Saved views" });
    await user.click(trigger);
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(trigger).toHaveAttribute("aria-pressed", "true");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(trigger).toHaveAttribute("aria-pressed", "false");
    expect(trigger).toHaveFocus();
  });

  it("leaves focus with an outside control after dismissal", async () => {
    const user = userEvent.setup();
    render(
      <NavigationShellProvider>
        <RailSelector />
        <button>Outside</button>
      </NavigationShellProvider>,
    );
    const trigger = screen.getByRole("button", { name: "Saved views" });
    const outside = screen.getByRole("button", { name: "Outside" });
    await user.click(trigger);
    await user.type(screen.getByRole("textbox"), "work");
    await user.click(outside);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(trigger).toHaveAttribute("aria-pressed", "false");
    expect(outside).toHaveFocus();
    await user.click(trigger);
    expect(screen.getByRole("textbox")).toHaveValue("");
  });

  it("delivers a pending request only to the first mounted selector", async () => {
    const user = userEvent.setup();
    const shell = (mounted: boolean) => (
      <NavigationShellProvider>
        <RailRequest />
        {mounted && <RailSelector />}
      </NavigationShellProvider>
    );
    const { rerender } = render(shell(false));
    await user.click(screen.getByRole("button", { name: "Open saved views from rail" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    rerender(shell(true));
    expect(await screen.findByRole("dialog")).toBeVisible();
    rerender(shell(false));
    rerender(shell(true));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Saved views" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("drops a pending request when leaving Library before the selector mounts", async () => {
    const user = userEvent.setup();
    const shell = (pathname: string, mounted = false) => (
      <NavigationShellProvider pathname={pathname}>
        <RailRequest />
        {mounted && <RailSelector />}
      </NavigationShellProvider>
    );
    const { rerender } = render(shell("/search"));
    await user.click(screen.getByRole("button", { name: "Open saved views from rail" }));
    rerender(shell("/"));
    rerender(shell("/search"));
    rerender(shell("/", true));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("keeps a standalone picker independent of the rail", async () => {
    const user = userEvent.setup();
    render(
      <NavigationShellProvider>
        <RailSelector />
        <SavedViewSelector views={[view(2, "Search preset")]} activeId={2} {...handlerSpies()} />
      </NavigationShellProvider>,
    );
    await user.click(screen.getByRole("button", { name: /Search preset/ }));
    expect(screen.getByRole("dialog")).toHaveTextContent("Search preset");
    const rail = screen.getByRole("button", { name: "Saved views" });
    expect(rail).toHaveAttribute("aria-pressed", "false");
    expect(rail).toHaveAttribute("aria-expanded", "false");
  });

  it("names its dialog independently of the active view", async () => {
    const user = userEvent.setup();
    render(<SavedViewSelector views={[view(1, "Workshop")]} activeId={1} {...handlerSpies()} />);

    await user.click(screen.getByRole("button", { name: /Workshop/ }));

    expect(screen.getByRole("dialog", { name: "Saved views" })).toBeVisible();
  });

  it("returns focus from the portaled panel after Escape", async () => {
    const user = userEvent.setup();
    render(<SavedViewSelector views={[]} activeId={null} {...handlerSpies()} />);
    const trigger = screen.getByRole("button", { name: "Saved views" });
    await user.click(trigger);
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(trigger).toHaveFocus();
  });

  it("searches a long saved-view list and applies the chosen view", async () => {
    const user = userEvent.setup();
    const handlers = handlerSpies();
    const views = [view(1, "Ready to print"), view(2, "Needs supports"), view(3, "Favorites")];
    render(<SavedViewSelector views={views} activeId={null} {...handlers} />);

    await user.click(screen.getByRole("button", { name: /saved views/i }));
    await user.type(screen.getByRole("textbox", { name: /find a saved view/i }), "support");
    expect(screen.queryByText("Ready to print")).not.toBeInTheDocument();
    await user.click(screen.getByText("Needs supports"));

    expect(handlers.onSelect).toHaveBeenCalledWith(views[1]);
  });

  it("updates and renames saved views from the selector", async () => {
    const user = userEvent.setup();
    const saved = view(1, "Workshop");
    const handlers = handlerSpies();
    handlers.onUpdate.mockResolvedValue(undefined);
    handlers.onRename.mockResolvedValue(undefined);
    render(<SavedViewSelector views={[saved]} activeId={1} {...handlers} />);

    await user.click(screen.getByRole("button", { name: /workshop/i }));
    await user.click(screen.getByRole("button", { name: "Update Workshop" }));
    expect(handlers.onUpdate).toHaveBeenCalledWith(saved);
    await user.click(screen.getByRole("button", { name: "Rename Workshop" }));
    const input = screen.getByDisplayValue("Workshop");
    await user.clear(input);
    await user.type(input, "Daily prints");
    await user.click(
      screen
        .getByRole("dialog", { name: /rename saved view/i })
        .querySelector('button[type="submit"]')!,
    );
    expect(handlers.onRename).toHaveBeenCalledWith(saved, "Daily prints");
  });

  it("exposes a focused rename field", async () => {
    const user = userEvent.setup();
    const handlers = handlerSpies();
    render(<SavedViewSelector views={[view(1, "Workshop")]} activeId={null} {...handlers} />);
    await user.click(screen.getByRole("button", { name: /Saved views/ }));
    await user.click(screen.getByRole("button", { name: "Rename Workshop" }));
    const input = screen.getByRole<HTMLInputElement>("textbox", { name: "View name" });
    expect(input).toHaveFocus();
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe("Workshop".length);
    await user.keyboard("Daily prints{Enter}");
    expect(handlers.onRename).toHaveBeenCalledWith(view(1, "Workshop"), "Daily prints");
  });

  it("cancels a keyboard rename without saving", async () => {
    const user = userEvent.setup();
    const handlers = handlerSpies();
    render(<SavedViewSelector views={[view(1, "Workshop")]} activeId={null} {...handlers} />);
    await user.click(screen.getByRole("button", { name: /Saved views/ }));
    await user.click(screen.getByRole("button", { name: "Rename Workshop" }));
    await user.keyboard("Discarded{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Rename saved view" })).toBeNull(),
    );
    expect(handlers.onRename).not.toHaveBeenCalled();
  });

  it("starts saving current filters from the selector", async () => {
    const user = userEvent.setup();
    const handlers = handlerSpies();
    render(<SavedViewSelector views={[]} activeId={null} {...handlers} />);
    await user.click(screen.getByRole("button", { name: /saved views/i }));
    await user.click(screen.getByRole("button", { name: /save current view/i }));
    expect(handlers.onCreate).toHaveBeenCalledTimes(1);
  });

  it("marks an active saved view when current filters have changed", () => {
    const saved = view(1, "Workshop");
    render(<SavedViewSelector views={[saved]} activeId={1} modified {...handlerSpies()} />);
    expect(screen.getByLabelText("Modified saved view")).toBeInTheDocument();
  });
  it("shows loading while the first list is pending", async () => {
    render(
      <SavedViewSelector
        views={[]}
        activeId={null}
        readState={{ status: "loading" }}
        {...handlerSpies()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    expect(screen.getByText("Loading saved views…")).toBeVisible();
    expect(screen.queryByText("No saved views yet")).toBeNull();
    expect(screen.getByRole("button", { name: /Save current view/ })).toBeDisabled();
  });
  it("offers retry after a failed list", async () => {
    render(
      <SavedViewSelector
        views={[]}
        activeId={null}
        readState={{ status: "error", retry: () => {} }}
        {...handlerSpies()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    expect(screen.getByText("Could not load saved views")).toBeVisible();
    expect(screen.getByRole("button", { name: "Retry saved views" })).toBeEnabled();
    expect(screen.queryByText("No saved views yet")).toBeNull();
  });
  it("preserves a newer rename draft after acknowledgement", async () => {
    const pending = Promise.withResolvers<void>();
    const handlers = handlerSpies();
    handlers.onRename.mockReturnValue(pending.promise);
    render(<SavedViewSelector views={[view(1, "Workshop")]} activeId={null} {...handlers} />);
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    await userEvent.click(screen.getByRole("button", { name: "Rename Workshop" }));
    const dialog = screen.getByRole("dialog", { name: "Rename saved view" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Rename" }));
    await userEvent.type(within(dialog).getByRole("textbox"), " later");
    await act(async () => pending.resolve());
    expect(screen.getByRole("dialog", { name: "Rename saved view" })).toBeVisible();
    expect(within(dialog).getByRole("textbox")).toHaveValue("Workshop later");
  });
  it("preserves a reopened rename dialog after acknowledgement", async () => {
    const pending = Promise.withResolvers<void>();
    const handlers = handlerSpies();
    handlers.onRename.mockReturnValue(pending.promise);
    render(<SavedViewSelector views={[view(1, "Workshop")]} activeId={null} {...handlers} />);
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    await userEvent.click(screen.getByRole("button", { name: "Rename Workshop" }));
    const dialog = screen.getByRole("dialog", { name: "Rename saved view" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Rename" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    await userEvent.click(screen.getByRole("button", { name: "Rename Workshop" }));
    await act(async () => pending.resolve());
    expect(screen.getByRole("dialog", { name: "Rename saved view" })).toBeVisible();
  });
  it("retains rename input after failure", async () => {
    const handlers = handlerSpies();
    handlers.onRename.mockRejectedValue(new Error("saved_view_name_exists"));
    render(<SavedViewSelector views={[view(1, "Workshop")]} activeId={null} {...handlers} />);
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    await userEvent.click(screen.getByRole("button", { name: "Rename Workshop" }));
    const dialog = screen.getByRole("dialog", { name: "Rename saved view" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Rename" }));
    expect(within(dialog).getByRole("textbox")).toHaveValue("Workshop");
    expect(dialog).toBeVisible();
  });
  it("retains delete confirmation after failure", async () => {
    const handlers = handlerSpies();
    handlers.onDelete.mockRejectedValue(new Error("delete_failed"));
    render(<SavedViewSelector views={[view(1, "Workshop")]} activeId={null} {...handlers} />);
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    await userEvent.click(screen.getByRole("button", { name: "Delete Workshop" }));
    const dialog = screen.getByRole("dialog", { name: "Delete saved view?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(dialog).toBeVisible();
  });
  it("preserves a reopened delete confirmation after acknowledgement", async () => {
    const pending = Promise.withResolvers<void>();
    const handlers = handlerSpies();
    handlers.onDelete.mockReturnValue(pending.promise);
    render(
      <SavedViewSelector
        views={[view(1, "Workshop"), view(2, "Next view")]}
        activeId={null}
        {...handlers}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    await userEvent.click(screen.getByRole("button", { name: "Delete Workshop" }));
    const first = screen.getByRole("dialog", { name: "Delete saved view?" });
    await userEvent.click(within(first).getByRole("button", { name: "Delete" }));
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    await userEvent.click(screen.getByRole("button", { name: "Delete Next view" }));

    await act(async () => pending.resolve());

    expect(screen.getByRole("dialog", { name: "Delete saved view?" })).toHaveTextContent(
      "Next view",
    );
  });
});
