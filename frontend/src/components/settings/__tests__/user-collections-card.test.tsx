/** What one person can open: every change is written when it is chosen, on its own row. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { UserCollectionsCard } from "@/components/settings/user-collections-card";
import { aUser } from "@/test-support/account";
import { aCollectionGrant } from "@/test-support/permissions";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { CollectionGrantRead } from "@/types";

const PATH = "/api/v1/admin/users/2/collections";
const WRITE = "/api/v1/collections/5/permissions/2";

function renderCard(items: CollectionGrantRead[] = [aCollectionGrant()], routes: RouteTable = {}) {
  return renderApp(<UserCollectionsCard person={aUser()} />, {
    routes: { [`GET ${PATH}`]: () => json({ items, next_cursor: null }), ...routes },
  });
}

async function openMenu(name = "Functional") {
  const trigger = await screen.findByRole("button", { name: new RegExp(`^Access to ${name}:`) });
  await userEvent.click(trigger);
  return within(await screen.findByRole("menu", { name: `Access to ${name}` }));
}

describe("UserCollectionsCard", () => {
  it("names a nested collection with its parents", async () => {
    renderCard([aCollectionGrant({ name: "Hinges", display_path: "Functional/Hinges" })]);

    expect(await screen.findByRole("listitem")).toHaveTextContent("Functional / Hinges");
  });

  it("counts the Models the access opens", async () => {
    renderCard([aCollectionGrant({ model_count: 1, include_descendants: false })]);

    expect(await screen.findByText("1 Model")).toBeVisible();
  });

  it("says that the sub-collections are included", async () => {
    renderCard();

    expect(await screen.findByText("12 Models, with subcollections")).toBeVisible();
  });

  it("explains each level where it is chosen", async () => {
    renderCard();

    const menu = await openMenu();

    expect(menu.getByRole("menuitemradio", { name: /Edit/ })).toBeChecked();
    expect(menu.getByText("Open and download Models")).toBeVisible();
    expect(menu.getByText("Also manage the collection itself")).toBeVisible();
  });

  it("writes a level as soon as it is chosen", async () => {
    const app = renderCard();
    app.route({ [`PUT ${WRITE}`]: () => json({}) });
    const menu = await openMenu();

    await userEvent.click(menu.getByRole("menuitemradio", { name: /^View/ }));

    await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({
      role: "view",
      include_descendants: true,
    });
  });

  it("writes nothing when the current level is chosen again", async () => {
    const app = renderCard();
    const menu = await openMenu();

    await userEvent.click(menu.getByRole("menuitemradio", { name: /^Edit/ }));

    expect(app.requestsWithMethod("PUT")).toHaveLength(0);
  });

  it("leaves the sub-collections out without changing the level", async () => {
    const app = renderCard();
    app.route({ [`PUT ${WRITE}`]: () => json({}) });
    const menu = await openMenu();

    await userEvent.click(menu.getByRole("menuitemcheckbox", { name: "Include subcollections" }));

    await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({
      role: "edit",
      include_descendants: false,
    });
  });

  it("removes the access from its menu", async () => {
    const app = renderCard();
    const menu = await openMenu();
    app.route({
      [`DELETE ${WRITE}`]: () => json(null, 204),
      [`GET ${PATH}`]: () => json({ items: [], next_cursor: null }),
    });

    await userEvent.click(menu.getByRole("menuitem", { name: "Remove access" }));

    expect(await screen.findByText("maker cannot open any collection yet.")).toBeVisible();
    expect(app.requestsWithMethod("DELETE")).toHaveLength(1);
  });

  it("puts the level back when the server refuses the change", async () => {
    const app = renderCard();
    app.route({ [`PUT ${WRITE}`]: () => json({ detail: "Command unavailable" }, 503) });
    const menu = await openMenu();

    await userEvent.click(menu.getByRole("menuitemradio", { name: /^Admin/ }));

    expect(
      await screen.findByText("The server had a problem. Try again in a moment."),
    ).toBeVisible();
    expect(await screen.findByRole("button", { name: "Access to Functional: Edit" })).toBeEnabled();
  });

  it("keeps other rows usable while one is being written", async () => {
    const app = renderCard([
      aCollectionGrant(),
      aCollectionGrant({ collection_id: 6, name: "Toys", display_path: "Toys" }),
    ]);
    app.route({ [`PUT ${WRITE}`]: () => new Promise<Response>(() => {}) });
    const menu = await openMenu();

    await userEvent.click(menu.getByRole("menuitemradio", { name: /^Admin/ }));

    expect(
      await screen.findByRole("button", { name: "Access to Functional: Admin" }),
    ).toBeDisabled();
    expect(screen.getByRole("button", { name: "Access to Toys: Edit" })).toBeEnabled();
  });

  it("offers a retry when the access cannot be read", async () => {
    const app = renderCard([], {
      [`GET ${PATH}`]: () => json({ detail: "unavailable" }, 503),
    });
    const failure = await screen.findByRole("alert");
    expect(failure).toHaveTextContent("Collection access could not be loaded.");
    expect(screen.getByRole("button", { name: "Add collections" })).toBeDisabled();

    app.route({ [`GET ${PATH}`]: () => json({ items: [aCollectionGrant()], next_cursor: null }) });
    await userEvent.click(within(failure).getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("listitem")).toHaveTextContent("Functional");
  });

  it("loads the next page with the server's cursor", async () => {
    renderCard([], {
      [`GET ${PATH}`]: () => json({ items: [aCollectionGrant()], next_cursor: "opaque" }),
      [`GET ${PATH}?cursor=opaque`]: () =>
        json({
          items: [aCollectionGrant({ collection_id: 6, name: "Toys", display_path: "Toys" })],
          next_cursor: null,
        }),
    });

    await userEvent.click(await screen.findByRole("button", { name: "Show more" }));

    expect(await screen.findByText("Toys")).toBeVisible();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });
});
