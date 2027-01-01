import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { LocalInventory, useInventory } from "@/features/inventory";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { Spool } from "@/types/inventory";

import english from "@/features/inventory/messages/en.json";

export const INVENTORY = "/api/v1/inventory";

export function renderInventory(spools: Spool[], { routes, ...options }: RenderAppOptions = {}) {
  function Inventory() {
    return <LocalInventory read={useInventory()} />;
  }
  let stored = spools;
  const app = renderApp(<Inventory />, {
    at: "/materials",
    ...options,
    seed: [[["feature-messages", "inventory", "en"], english], ...(options.seed ?? [])],
    routes: {
      "GET /api/v1/filament-profiles": () => json([]),
      [`GET ${INVENTORY}`]: () =>
        json({ source: stored.length > 0 ? "local" : "unconfigured", spools: stored }),
      ...routes,
    },
  });
  return {
    ...app,
    accept: (request: string, receipt: Spool) =>
      app.route({
        [request]: () => {
          stored = [...stored.filter(({ id }) => id !== receipt.id), receipt];
          return json(receipt);
        },
      }),
    changeElsewhere: (next: Spool[]) => {
      stored = next;
    },
    sent: (method: string) =>
      app
        .requestsWithMethod(method)
        .filter(({ url }) => url !== "/api/v1/events/ticket")
        .map(({ url, body }) => ({ url, body: JSON.parse(body) })),
  };
}

export const spoolRow = (name: string | RegExp) =>
  screen.findByRole("row", { name }, { timeout: 5000 });

export async function openFromRow(name: RegExp, action: string) {
  await userEvent.click(within(await spoolRow(name)).getByRole("button", { name: action }));
  return within(await screen.findByRole("dialog"));
}

export async function openFromMenu(spool: string, action: string) {
  await userEvent.click(await screen.findByRole("button", { name: `More actions for ${spool}` }));
  await userEvent.click(screen.getByRole("menuitem", { name: action }));
}

/** Replace what a field holds in one step, as a paste does. */
export async function enter(field: HTMLElement, value: string) {
  await userEvent.clear(field);
  await userEvent.click(field);
  await userEvent.paste(value);
}
