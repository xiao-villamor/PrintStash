/*
 * Saved views on the Search page.
 *
 * The menu is the only place a user sees their saved searches. Until the list
 * has loaded it cannot say the user has none: a slow or failed read must read
 * as loading or as a failure with a retry, never as "No saved views yet",
 * which would invite the user to recreate views that still exist.
 */

import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { SearchSavedViews } from "@/components/search-saved-views";
import { adminSession, json, renderApp } from "@/test-support/render";
import type { SavedViewFilters } from "@/types";

const NO_FILTERS: SavedViewFilters = {
  library_view: "all",
  direct: false,
  tag: [],
  favorites: false,
};

describe("SearchSavedViews", () => {
  it("does not save a name made only of spaces", async () => {
    const user = userEvent.setup();
    const app = renderApp(<SearchSavedViews filters={NO_FILTERS} onSelect={() => {}} />, {
      auth: adminSession(),
      routes: { "GET /api/v1/saved-views": json([]) },
    });
    await user.click(await screen.findByRole("button", { name: /Saved views/ }));
    await user.click(await screen.findByRole("button", { name: /Save current view/ }));

    await user.type(screen.getByRole("textbox", { name: "View name" }), "   {Enter}");

    expect(screen.getByRole("button", { name: "Save view" })).toBeDisabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("reports a failed read of saved views instead of an empty list", async () => {
    const user = userEvent.setup();
    renderApp(<SearchSavedViews filters={NO_FILTERS} onSelect={() => {}} />, {
      routes: { "GET /api/v1/saved-views": json({ detail: "server_error" }, 500) },
    });

    await user.click(await screen.findByRole("button", { name: /Saved views/ }));

    expect(await screen.findByText("Could not load saved views")).toBeVisible();
    expect(screen.queryByText("No saved views yet")).not.toBeInTheDocument();
  });
});
