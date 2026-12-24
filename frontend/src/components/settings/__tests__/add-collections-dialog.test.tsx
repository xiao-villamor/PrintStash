/** Several collections, one level, one request. */
import { useInfiniteQuery } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AddCollectionsDialog } from "@/components/settings/add-collections-dialog";
import { userCollectionsOptions } from "@/lib/queries/settings-access";
import { aUser } from "@/test-support/account";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { aCollection } from "@/test-support/factories";
import { aCollectionGrant } from "@/test-support/permissions";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const PATH = "/api/v1/admin/users/2/collections";

function Dialog({ onClose }: { onClose: () => void }) {
  const grants = useInfiniteQuery(userCollectionsOptions(1, 2));
  return <AddCollectionsDialog person={aUser()} grants={grants} onClose={onClose} />;
}

function renderDialog(
  collections = [aCollection({ id: 5, name: "Parts" }), aCollection({ id: 6, name: "Toys" })],
  routes: RouteTable = {},
) {
  const onClose = vi.fn<() => void>();
  const app = renderApp(<Dialog onClose={onClose} />, {
    routes: {
      ...collectionTreeRoutes(collections),
      [`GET ${PATH}`]: () => json({ items: [], next_cursor: null }),
      [`POST ${PATH}`]: () => json(null, 204),
      ...routes,
    },
  });
  return { ...app, onClose };
}

const choice = (name: string) => screen.findByRole("checkbox", { name });
const confirm = (name: string) => screen.getByRole("button", { name });

describe("AddCollectionsDialog", () => {
  it("gives the same access to every collection chosen", async () => {
    const app = renderDialog();
    await userEvent.click(await choice("Parts"));
    await userEvent.click(await choice("Toys"));

    await userEvent.click(confirm("Add 2 collections"));

    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
      collection_ids: [5, 6],
      role: "view",
      include_descendants: true,
    });
  });

  it("sends the level chosen for all of them", async () => {
    const app = renderDialog();
    await userEvent.click(await choice("Parts"));
    await userEvent.click(screen.getByRole("button", { name: "Access: View" }));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: /^Edit/ }));

    await userEvent.click(confirm("Add 1 collection"));

    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({ role: "edit" });
  });

  it("gives all collections through their own request", async () => {
    const app = renderDialog();
    app.route({ "PUT /api/v1/collections/permissions/all/2": () => json(null, 204) });
    await userEvent.click(await choice("All collections"));

    await userEvent.click(confirm("Add all collections"));

    await waitFor(() => expect(app.onClose).toHaveBeenCalledOnce());
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({ role: "view" });
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("shows what the person already has without offering it again", async () => {
    renderDialog(undefined, {
      [`GET ${PATH}`]: () =>
        json({ items: [aCollectionGrant({ role: "edit" })], next_cursor: null }),
    });

    const held = await choice("Parts");

    await waitFor(() => expect(held).toBeChecked());
    expect(held).toBeDisabled();
    expect(screen.getByText("Already Edit")).toBeVisible();
  });

  it("waits for a collection before it can add", async () => {
    renderDialog();
    await choice("Parts");

    expect(confirm("Add collections")).toBeDisabled();
  });

  it("finds a collection by name", async () => {
    renderDialog();
    await choice("Parts");

    await userEvent.type(screen.getByRole("searchbox", { name: "Search collections" }), "toy");

    await waitFor(() => expect(screen.queryByRole("checkbox", { name: "Parts" })).toBeNull());
    expect(await choice("Toys")).toBeVisible();
  });

  it("keeps what was chosen while the search changes", async () => {
    renderDialog();
    await userEvent.click(await choice("Parts"));

    await userEvent.type(screen.getByRole("searchbox", { name: "Search collections" }), "toy");
    await waitFor(() => expect(screen.queryByRole("checkbox", { name: "Parts" })).toBeNull());

    expect(confirm("Add 1 collection")).toBeEnabled();
  });

  it("says so when no collection matches", async () => {
    renderDialog([]);

    expect(await screen.findByText("No collections found.")).toBeVisible();
  });

  it("stays open with the choice after a refused request", async () => {
    const app = renderDialog();
    app.route({ [`POST ${PATH}`]: () => json({ detail: "Command unavailable" }, 503) });
    await userEvent.click(await choice("Parts"));

    await userEvent.click(confirm("Add 1 collection"));

    expect(
      await screen.findByText("The server had a problem. Try again in a moment."),
    ).toBeVisible();
    expect(app.onClose).not.toHaveBeenCalled();
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("checkbox", { name: "Parts" })).toBeChecked();
  });
});
