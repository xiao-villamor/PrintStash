/** Every printer is listed, so "no access" is something to see rather than something missing. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { UserPrintersCard } from "@/components/settings/user-printers-card";
import { aPrinterAccess } from "@/test-support/permissions";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { UserPrinterAccess } from "@/types";

const PATH = "/api/v1/admin/users/2/printers";
const ROLE = "/api/v1/printers/4/permissions/2";
const CAMERA = "/api/v1/printers/4/camera-permissions/2";

function renderCard(rows: UserPrinterAccess[] = [aPrinterAccess()], routes: RouteTable = {}) {
  return renderApp(<UserPrintersCard userId={2} />, {
    routes: { [`GET ${PATH}`]: () => json(rows), ...routes },
  });
}

async function openMenu() {
  await userEvent.click(await screen.findByRole("button", { name: /^Access to Voron:/ }));
  return within(await screen.findByRole("menu", { name: "Access to Voron" }));
}

describe("UserPrintersCard", () => {
  it("lists a printer the person cannot use", async () => {
    renderCard();

    expect(await screen.findByRole("button", { name: "Access to Voron: No access" })).toBeVisible();
    expect(screen.getByText("Ungrouped")).toBeVisible();
  });

  it("writes a printer level as soon as it is chosen", async () => {
    const app = renderCard();
    app.route({ [`PUT ${ROLE}`]: () => json({}) });
    const menu = await openMenu();

    await userEvent.click(menu.getByRole("menuitemradio", { name: /^Print/ }));

    await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({ role: "print" });
  });

  it("takes the printer away with No access", async () => {
    const app = renderCard([aPrinterAccess({ role: "print" })]);
    app.route({ [`DELETE ${ROLE}`]: () => json(null, 204) });
    const menu = await openMenu();

    await userEvent.click(menu.getByRole("menuitemradio", { name: /Hidden from this person/ }));

    await waitFor(() => expect(app.requestsWithMethod("DELETE")).toHaveLength(1));
    expect(app.requestsWithMethod("DELETE")[0].url).toContain(ROLE);
  });

  it("gives the cameras apart from the printer", async () => {
    const app = renderCard([aPrinterAccess({ role: "view" })]);
    app.route({ [`PUT ${CAMERA}`]: () => json({}) });
    const cameras = within((await openMenu()).getByRole("group", { name: "Cameras" }));

    await userEvent.click(cameras.getByRole("menuitemradio", { name: "Manage" }));

    await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
    expect(app.requestsWithMethod("PUT")[0].url).toContain(CAMERA);
    expect(JSON.parse(app.requestsWithMethod("PUT")[0].body)).toEqual({ role: "manage" });
  });

  it("shows camera access beside the printer level", async () => {
    renderCard([aPrinterAccess({ role: "view", camera_role: "view" })]);

    expect(await screen.findByText("View cameras")).toBeVisible();
  });

  it("says so when there are no printers yet", async () => {
    renderCard([]);

    expect(await screen.findByText("No printers have been added yet.")).toBeVisible();
  });

  it("offers a retry when the printers cannot be read", async () => {
    const app = renderCard([], {
      [`GET ${PATH}`]: () => json({ detail: "unavailable" }, 503),
    });
    const failure = await screen.findByRole("alert");
    expect(failure).toHaveTextContent("Printer access could not be loaded.");
    expect(screen.queryByText("No printers have been added yet.")).toBeNull();

    app.route({ [`GET ${PATH}`]: () => json([aPrinterAccess()]) });
    await userEvent.click(within(failure).getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("Voron")).toBeVisible();
  });
});
