import type { Locator, Page } from "@playwright/test";
import type { Intent } from "../../observer/world.ts";
import type { Call, Desk, Press } from "../act.ts";
import { button, clicking, openSettings } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { documentIn } from "../documents/acts.ts";
import { idOf } from "../library/desk.ts";
import { setIn } from "../sets/acts.ts";
import type { PeoplePlace, PeopleSteps } from "./steps.ts";

type Overstep = PeopleSteps["overstep"];

const REFUSALS = /answered (?:403|404)$/;
const access = (): PeoplePlace => ({ page: "access" });
const LABELS = { view: "View", edit: "Edit", admin: "Admin" };

/** Open the page of a person from the list, so that it reads again what they may open. */
async function openPerson(page: Page, person: string): Promise<Locator> {
  const sections = page.getByRole("navigation", { name: "Settings sections" });
  await button(sections, "Users").click();
  await button(page, `Open ${person}`).click();
  const card = page.getByRole("group", { name: "Collections", exact: true });
  await enabled(card, "Add collections").waitFor();
  return card;
}

const rowOf = (card: Locator, collection: string) =>
  card
    .getByRole("listitem")
    .filter({ has: card.page().getByText(collection.replaceAll("/", " / "), { exact: true }) });

/** A button that is ready to be pressed, once the page has read or saved what it needs. */
const enabled = (from: Locator, name: string | RegExp) =>
  from.getByRole("button", { name, exact: true, disabled: false });

const accessButton = (row: Locator) => row.getByRole("button", { name: /^Access to / });

async function openAdding(page: Page, card: Locator, person: string): Promise<Locator> {
  await button(card, "Add collections").click();
  return page.getByRole("dialog", { name: `Add collections for ${person}`, exact: true });
}

async function chooseRole(page: Page, role: keyof typeof LABELS) {
  await page.getByRole("menuitemradio", { name: new RegExp(`^${LABELS[role]}`) }).click();
}

/** Give a collection that the person does not have yet, in one write. */
async function adding(
  page: Page,
  card: Locator,
  { person, collection, role, deep }: PeopleSteps["grant"],
  twice: boolean,
): Promise<Press> {
  const dialog = await openAdding(page, card, person);
  const search = dialog.getByRole("searchbox", { name: "Search collections" });
  await search.fill(collection.split("/").at(-1) ?? "");
  await dialog.getByRole("checkbox", { name: collection, exact: true }).check();
  await button(dialog, /^Access: /).click();
  await chooseRole(page, role);
  await dialog.getByRole("switch", { name: "Include subcollections" }).setChecked(deep);
  return clicking(button(dialog, "Add 1 collection"), twice);
}

/**
 * Change what the person has already. The menu writes one thing at a time, and closes after it,
 * so nothing is pressed twice.
 */
async function changing(
  page: Page,
  row: Locator,
  { role, deep }: PeopleSteps["grant"],
): Promise<Press> {
  const access = accessButton(row);
  await access.click();
  const scope = page.getByRole("menuitemcheckbox", { name: "Include subcollections" });
  const level = page.getByRole("menuitemradio", { name: new RegExp(`^${LABELS[role]}`) });
  if ((await scope.isChecked()) !== deep) {
    if (await level.isChecked()) return clicking(scope, false);
    await scope.click();
    await enabled(row, /^Access to /).waitFor();
    await access.click();
  }
  return clicking(level, false);
}

/** The identity of somebody with an account. */
export async function personId(call: Call, name: string): Promise<number> {
  const people: { id: number; username: string }[] = await (
    await call("GET", "admin/users")
  ).json();
  const found = people.find(({ username }) => username === name);
  if (!found) throw new Error(`The colleague finds nobody called ${name}`);
  return found.id;
}

const rightsPath = async (desk: Desk, person: string, collection: string) =>
  `collections/${idOf(desk, "collection", collection)}/permissions/${await personId(desk.call, person)}`;

const takenBy = (person: string) => `Taken by ${person}`;
const LOOKING = { role: "view", deep: false } as const;

function wantedBy(step: Overstep): Intent {
  const { person } = step;
  const name = takenBy(person);
  switch (step.tries) {
    case "create": {
      const document = { name, holds: "text" as const, content: "" };
      return { do: "add-document", at: { collection: step.collection }, document };
    }
    case "move":
      return { do: "edit", models: [step.model], set: { collection: step.to } };
    case "share":
      return { do: "grant", person: step.to, grant: { collection: step.collection, ...LOOKING } };
    case "raise": {
      const { collection } = step;
      return { do: "grant", person, grant: { collection, role: "admin", deep: true } };
    }
  }
  const isRename = step.tries === "rename";
  if ("model" in step)
    return isRename
      ? { do: "edit", models: [step.model], set: { name } }
      : { do: "delete", models: [step.model] };
  if ("document" in step) {
    const { document, collection } = step;
    return isRename
      ? { do: "edit-document", at: { collection }, document, set: { name } }
      : { do: "trash-document", at: { collection }, document };
  }
  if ("set" in step)
    return isRename
      ? { do: "edit-set", set: step.set, to: { name } }
      : { do: "trash-set", set: step.set };
  return { do: "delete-collection", collection: step.collection };
}

type Asked = {
  method: string;
  path: string;
  body?: Record<string, string | number | boolean | null>;
};

async function askedBy(desk: Desk, step: Overstep): Promise<Asked> {
  const at = (collection: string | null) =>
    collection === null ? null : idOf(desk, "collection", collection);
  const name = takenBy(step.person);
  switch (step.tries) {
    case "create":
      return {
        method: "POST",
        path: "documents",
        body: { name, collection_id: at(step.collection) },
      };
    case "move": {
      const address = desk.stored.collections.find(({ path }) => path === step.to)?.address ?? "";
      const path = `models/${idOf(desk, "model", step.model)}`;
      return { method: "PATCH", path, body: { collection: address } };
    }
    case "share":
    case "raise": {
      const [to, given] =
        step.tries === "share"
          ? [step.to, LOOKING]
          : [step.person, { role: "admin", deep: true } as const];
      const path = await rightsPath(desk, to, step.collection);
      return { method: "PUT", path, body: { role: given.role, include_descendants: given.deep } };
    }
  }
  const change = (method: string, path: string): Asked =>
    step.tries === "rename" ? { method, path, body: { name } } : { method: "DELETE", path };
  if ("model" in step) return change("PATCH", `models/${idOf(desk, "model", step.model)}`);
  if ("document" in step) return change("PUT", `documents/${documentIn(desk, step)}`);
  if ("set" in step) return change("PATCH", `multipart-models/${setIn(desk, step.set)}`);
  return { method: "DELETE", path: `collections/${at(step.collection)}?recursive=true` };
}

async function overstep(desk: Desk, step: Overstep): Promise<void> {
  const { method, path, body } = await askedBy(desk, step);
  const theirs = desk.as(step.person);
  const isEdit = step.tries === "rename" || step.tries === "move";
  const contract = isEdit && {
    "If-Match": (await desk.call("GET", path)).headers.get("ETag") ?? "",
    "X-PrintStash-Edit-Contract": "conditional-v1",
  };
  await theirs(method, path, body && JSON.stringify(body), contract || undefined);
}

/** Who is at the browser, and what they may do. */
export const peopleActs: ActsOf<PeopleSteps> = {
  "come-in": {
    does: "look",
    weight: 5,
    look: (_page, { person }, seat) => seat.comeIn(person),
    enters: ({ person }) => ({ person }),
  },
  "open-access": {
    does: "look",
    weight: 2,
    leadsTo: access,
    look: (page) => openSettings(page, "Users"),
  },
  grant: {
    does: "change",
    isAdministrators: true,
    weight: 6,
    where: access,
    fit: (offer, wanted) =>
      offer.person === wanted.person && offer.collection === wanted.collection ? wanted : null,
    asks: ({ person, collection, role, deep }) => ({
      do: "grant",
      person,
      grant: { collection, role, deep },
    }),
    changes: () => [],
    prepare: async (page, step, { twice }) => {
      const card = await openPerson(page, step.person);
      const row = rowOf(card, step.collection);
      return (await row.count()) ? changing(page, row, step) : adding(page, card, step, twice);
    },
    byColleague: async (desk, { person, collection, role, deep }) =>
      void (await desk.call(
        "PUT",
        await rightsPath(desk, person, collection),
        JSON.stringify({ role, include_descendants: deep }),
      )),
  },
  "grant-all": {
    does: "change",
    isAdministrators: true,
    weight: 3,
    where: access,
    asks: ({ person, role }) => ({ do: "grant-all", person, role }),
    changes: () => [],
    prepare: async (page, { person, role }, { twice }) => {
      const dialog = await openAdding(page, await openPerson(page, person), person);
      await dialog.getByRole("checkbox", { name: "All collections", exact: true }).check();
      await button(dialog, /^Access: /).click();
      await chooseRole(page, role);
      return clicking(button(dialog, "Add all collections"), twice);
    },
    byColleague: async ({ call }, { person, role }) =>
      void (await call(
        "PUT",
        `collections/permissions/all/${await personId(call, person)}`,
        JSON.stringify({ role }),
      )),
  },
  withdraw: {
    does: "change",
    isAdministrators: true,
    weight: 5,
    isLive: true,
    canDouble: false,
    where: access,
    asks: ({ person, collection }) => ({ do: "withdraw", person, collection }),
    changes: () => [],
    prepare: async (page, { person, collection }) => {
      const card = await openPerson(page, person);
      await accessButton(rowOf(card, collection)).click();
      return clicking(page.getByRole("menuitem", { name: "Remove access", exact: true }), false);
    },
    byColleague: async (desk, { person, collection }) =>
      void (await desk.call("DELETE", await rightsPath(desk, person, collection))),
  },
  overstep: {
    does: "change",
    weight: 1,
    isTheirsAlone: true,
    asks: wantedBy,
    isRefused: () => true,
    changes: () => [],
    prepare: () => Promise.reject(new Error("No page lets anybody try this")),
    byColleague: async (desk, step) => {
      await overstep(desk, step).catch((error: Error) => {
        if (!REFUSALS.test(error.message)) throw error;
      });
    },
  },
};
