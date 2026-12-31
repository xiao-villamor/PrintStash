/*
 * Making and revoking the public links of a Collection.
 *
 * A link hands the Collection to anybody who has it, so the risky options start
 * switched off and a revoked link leaves the list.
 */

import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CollectionShareDialog } from "@/components/collection-share-dialog";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { aCollectionShare } from "@/test-support/sharing";
import type { CollectionShareRead } from "@/types/sharing";

const API = "/api/v1/collections/4/shares";

function renderDialog(links: CollectionShareRead[] = [], routes: RouteTable = {}) {
  return renderApp(
    <CollectionShareDialog collection={{ id: 4, name: "Gifts" }} onClose={() => {}} />,
    { routes: { [`GET ${API}`]: json(links), ...routes } },
  );
}

const created = json({ ...aCollectionShare(), token: "tok", url: "/share/collection/tok" }, 201);

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("CollectionShareDialog", () => {
  it("names the collection in the Spanish dialog title", async () => {
    renderApp(
      <CollectionShareDialog collection={{ id: 4, name: "Customer orders" }} onClose={() => {}} />,
      {
        locale: "es",
        routes: { [`GET ${API}`]: json([]) },
      },
    );
    expect(
      await screen.findByRole("dialog", { name: "Compartir la colección “Customer orders”" }),
    ).toBeVisible();
  });

  it("starts with the risky options switched off", async () => {
    const { requestsWithMethod } = renderDialog([], { [`POST ${API}`]: created });
    await screen.findByText("No share links yet.");
    await userEvent.click(screen.getByRole("button", { name: "Create link" }));
    expect(
      await screen.findByDisplayValue(`${window.location.origin}/share/collection/tok`),
    ).toBeVisible();
    expect(JSON.parse(requestsWithMethod("POST")[0].body)).toEqual({
      expires_in_days: 7,
      include_descendants: true,
      allow_download: false,
      allow_requests: false,
    });
  });

  it("sends the options that were switched", async () => {
    const { requestsWithMethod } = renderDialog([], { [`POST ${API}`]: created });
    await userEvent.click(screen.getByRole("switch", { name: "Allow file download" }));
    await userEvent.click(screen.getByRole("switch", { name: "Include subcollections" }));
    await userEvent.click(screen.getByRole("switch", { name: /Allow print requests/ }));
    await userEvent.click(screen.getByRole("button", { name: "Create link" }));
    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(requestsWithMethod("POST")[0].body)).toMatchObject({
      include_descendants: false,
      allow_download: true,
      allow_requests: true,
    });
  });

  it("says where a print request will be noticed once requests are allowed", async () => {
    renderDialog([], {
      "GET /api/v1/notifications/reach?event=print_request_received": json({ reach: "sent" }),
    });
    const line = /also goes to your notification channels/;
    expect(screen.queryByText(line)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("switch", { name: /Allow print requests/ }));
    expect(await screen.findByText(line)).toBeVisible();
  });

  it("refuses an expiry outside a year", async () => {
    const { requestsWithMethod } = renderDialog();
    const days = screen.getByLabelText("Expires (days)");
    await userEvent.clear(days);
    await userEvent.type(days, "366");
    await userEvent.click(screen.getByRole("button", { name: "Create link" }));
    expect(screen.getByText("Enter a whole number of days from 1 to 365.")).toBeVisible();
    expect(requestsWithMethod("POST")).toEqual([]);
  });

  it("explains a subcollection that cannot be shared", async () => {
    renderDialog([], { [`POST ${API}`]: json({ detail: "subcollection_share_denied" }, 403) });
    await userEvent.click(screen.getByRole("button", { name: "Create link" }));
    expect(await screen.findByText(/You cannot share every subcollection/)).toBeVisible();
  });

  it("takes a revoked link off the list", async () => {
    const { route } = renderDialog([aCollectionShare({ allow_requests: true })]);
    expect(await screen.findByText("Active · with subcollections · print requests")).toBeVisible();
    route({ [`DELETE ${API}/11`]: json(aCollectionShare()), [`GET ${API}`]: json([]) });
    await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
    expect(await screen.findByText("No share links yet.")).toBeVisible();
  });
});
