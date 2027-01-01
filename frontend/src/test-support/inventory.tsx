/** Renders the local inventory over a small in-memory server that applies each confirmed write. */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { LocalInventory, useInventory } from "@/features/inventory";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { Spool } from "@/types/inventory";

await import("@/features/inventory/messages/en.json");

export const INVENTORY = "/api/v1/inventory";

export function renderInventory(spools: Spool[], { routes, ...options }: RenderAppOptions = {}) {
  function Inventory() {
    return <LocalInventory read={useInventory()} />;
  }
  let stored = spools;
  const app = renderApp(<Inventory />, {
    at: "/materials",
    ...options,
    routes: {
      [`GET ${INVENTORY}`]: () =>
        json({ source: stored.length > 0 ? "local" : "unconfigured", spools: stored }),
      ...routes,
    },
  });
  return {
    ...app,
    /** Answer one write with this spool, and keep it for later reads. */
    accept: (request: string, receipt: Spool) =>
      app.route({
        [request]: () => {
          stored = [...stored.filter(({ id }) => id !== receipt.id), receipt];
          return json(receipt);
        },
      }),
    /** Another person changes the stock on the server. */
    changeElsewhere: (next: Spool[]) => {
      stored = next;
    },
    sent: (method: string) =>
      app.requestsWithMethod(method).map(({ url, body }) => ({ url, body: JSON.parse(body) })),
  };
}

export const spoolRow = (name: string | RegExp) => screen.findByRole("row", { name });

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
