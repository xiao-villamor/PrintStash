/** The phone drawer carries the tree-bar commands that only the desktop pane shows elsewhere. */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MobileFilterDrawer } from "@/components/mobile-filter-drawer";
import type { LibraryViewMode } from "@/features/library/url";
import { outlinerRoutes } from "@/test-support/outliner";
import { renderApp } from "@/test-support/render";

describe("MobileFilterDrawer", () => {
  it("collapses sets from the drawer", async () => {
    const user = userEvent.setup();
    const onLibraryViewChange = vi.fn<(view: LibraryViewMode) => void>();
    renderApp(
      <MobileFilterDrawer
        open
        onClose={vi.fn<() => void>()}
        outlinerFilters={{}}
        tags={[]}
        printers={[]}
        selectedCollection={null}
        selectedTags={[]}
        selectedPrinterId={null}
        selectedPrinterPresence={null}
        onCollectionChange={vi.fn<() => void>()}
        onTagsChange={vi.fn<() => void>()}
        onPrinterChange={vi.fn<() => void>()}
        onPrinterPresenceChange={vi.fn<() => void>()}
        onCreateCollection={vi.fn<() => void>()}
        libraryView="all"
        onLibraryViewChange={onLibraryViewChange}
      />,
      { routes: outlinerRoutes([]) },
    );
    const drawer = await screen.findByRole("dialog", { name: "Library" });

    await user.click(within(drawer).getByRole("button", { name: "Collapse sets" }));

    expect(onLibraryViewChange).toHaveBeenCalledWith("grouped");
  });
});
