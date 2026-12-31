/*
 * The right-click menu on a multipart set card.
 *
 * Models and collections open a custom menu where the pointer is; a multipart
 * card that falls through to the browser's own menu is the failure, because it
 * offers "Open link in new tab" instead of the library's actions. The menu must
 * open for the pointer and the keyboard, and only offer tag editing to someone
 * who may edit the set.
 */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { MultipartModelCard } from "@/components/multipart-model-card";
import { json, renderApp } from "@/test-support/render";
import type { MultipartModelListItem } from "@/types";

const item: MultipartModelListItem = {
  edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  edit_version: 1,
  id: 7,
  name: "Model Rocket Kit",
  slug: "model-rocket-kit",
  description: null,
  collection: null,
  collection_id: null,
  collection_label: null,
  part_count: 3,
  available_part_count: 3,
  model_count: 3,
  guide_count: 0,
  cover_model_id: null,
  cover_image_url: null,
  cover_image_uploaded: false,
  cover_thumbnail_url: null,
  member_model_ids: [],
  tags: [],
  starred: false,
  effective_role: "admin",
  updated_at: "2026-07-13T12:00:00Z",
};

function renderCard(
  over: Partial<MultipartModelListItem> = {},
  onEditTags = vi.fn<(i: MultipartModelListItem) => void>(),
) {
  const view = renderApp(
    <MultipartModelCard item={{ ...item, ...over }} onEditTags={onEditTags} />,
    {
      routes: {
        "PUT /api/v1/multipart-models/7/star": json({ multipart_model_id: 7, starred: true }),
      },
    },
  );
  return { ...view, onEditTags };
}

describe("MultipartModelCard menu", () => {
  it("opens the library menu on right click", async () => {
    renderCard();

    fireEvent.contextMenu(screen.getByRole("link", { name: "Model Rocket Kit" }));

    expect(await screen.findByRole("menu")).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Open page" })).toBeVisible();
    expect(
      screen.getByRole("menuitem", { name: "Add Model Rocket Kit to favorites" }),
    ).toBeVisible();
  });

  it("opens the menu from the keyboard", async () => {
    renderCard();

    fireEvent.keyDown(screen.getByRole("link", { name: "Model Rocket Kit" }), {
      key: "ContextMenu",
    });

    expect(await screen.findByRole("menu")).toBeInTheDocument();
  });

  it("favorites the set from the menu", async () => {
    const user = userEvent.setup();
    const { requestsWithMethod } = renderCard();

    fireEvent.contextMenu(screen.getByRole("link", { name: "Model Rocket Kit" }));
    await user.click(
      await screen.findByRole("menuitem", { name: "Add Model Rocket Kit to favorites" }),
    );

    await waitFor(() =>
      expect(requestsWithMethod("PUT").some((call) => call.url.endsWith("/star"))).toBe(true),
    );
  });

  it("edits tags from the menu when the user can edit", async () => {
    const user = userEvent.setup();
    const { onEditTags } = renderCard();

    fireEvent.contextMenu(screen.getByRole("link", { name: "Model Rocket Kit" }));
    await user.click(await screen.findByRole("menuitem", { name: "Add tags to Model Rocket Kit" }));

    expect(onEditTags).toHaveBeenCalledWith(expect.objectContaining({ id: 7 }));
  });

  it("hides tag editing from a viewer", async () => {
    renderCard({ effective_role: "view" });

    fireEvent.contextMenu(screen.getByRole("link", { name: "Model Rocket Kit" }));
    await screen.findByRole("menu");

    expect(screen.queryByRole("menuitem", { name: /tags/i })).not.toBeInTheDocument();
  });
});
