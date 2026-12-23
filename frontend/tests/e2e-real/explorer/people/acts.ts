import type { Page } from "@playwright/test";
import type { Intent } from "../../observer/world.ts";
import type { Call, Desk } from "../act.ts";
import { button, clicking, openSettings } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { documentIn } from "../documents/acts.ts";
import { idOf } from "../library/desk.ts";
import { escaped } from "../names.ts";
import { setIn } from "../sets/acts.ts";
import type { PeoplePlace, PeopleSteps } from "./steps.ts";

const REFUSALS = /answered (?:403|404)$/;
const access = (): PeoplePlace => ({ page: "access" });
const LABELS = { view: "View", edit: "Edit", admin: "Admin" };

const accessCard = (page: Page) => page.getByRole("group", { name: "Collection access" });

async function choosePerson(page: Page, person: string) {
  const card = accessCard(page);
  await card
    .getByRole("combobox")
    .filter({ has: page.getByRole("option", { name: "Select user" }) })
    .selectOption({ label: person });
  return card;
}

async function chooseRole(page: Page, role: keyof typeof LABELS) {
  await accessCard(page)
    .getByRole("combobox")
    .filter({ has: page.getByRole("option", { name: "Admin", exact: true }) })
    .selectOption({ label: LABELS[role] });
}

async function chooseCollection(page: Page, person: string, collection: string) {
  const card = await choosePerson(page, person);
  await card.getByRole("checkbox", { name: "Select all collections" }).uncheck();
  await card.locator("button[aria-haspopup=dialog]").click();
  const picker = page.getByRole("dialog", { name: "Collection access", exact: true });
  await picker.getByPlaceholder("Find destination").fill(collection.split("/").at(-1) ?? "");
  await picker.getByRole("option", { name: new RegExp(`^${escaped(collection)} `) }).click();
  return card;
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

function wantedBy(step: PeopleSteps["overstep"]): Intent {
  const { person } = step;
  if ("model" in step)
    return step.tries === "rename"
      ? { do: "edit", models: [step.model], set: { name: `Taken by ${person}` } }
      : { do: "delete", models: [step.model] };
  const name = `Taken by ${person}`;
  if ("document" in step) {
    const { document, collection } = step;
    return step.tries === "rename"
      ? { do: "edit-document", at: { collection }, document, set: { name } }
      : { do: "trash-document", at: { collection }, document };
  }
  if ("set" in step)
    return step.tries === "rename"
      ? { do: "edit-set", set: step.set, to: { name } }
      : { do: "trash-set", set: step.set };
  const { collection } = step;
  return step.tries === "raise"
    ? { do: "grant", person, grant: { collection, role: "admin", deep: true } }
    : { do: "delete-collection", collection };
}

type Renaming = Exclude<PeopleSteps["overstep"], { tries: "delete" | "raise" }>;

/** Where the public API has something that can be renamed, and how it does that. */
function aimOf(desk: Desk, step: Renaming) {
  if ("model" in step)
    return { method: "PATCH", path: `models/${idOf(desk, "model", step.model)}` };
  if ("document" in step) return { method: "PUT", path: `documents/${documentIn(desk, step)}` };
  return { method: "PATCH", path: `multipart-models/${setIn(desk, step.set)}` };
}

async function overstep(desk: Desk, step: PeopleSteps["overstep"]): Promise<void> {
  const theirs = desk.as(step.person);
  if ("model" in step || "document" in step || "set" in step) {
    const { method, path } = aimOf(desk, step);
    if (step.tries === "delete") return void (await theirs("DELETE", path));
    const tag = (await desk.call("GET", path)).headers.get("ETag") ?? "";
    const name = JSON.stringify({ name: `Taken by ${step.person}` });
    const contract = { "If-Match": tag, "X-PrintStash-Edit-Contract": "conditional-v1" };
    return void (await theirs(method, path, name, contract));
  }
  if (step.tries === "raise") {
    const rights = JSON.stringify({ role: "admin", include_descendants: true });
    return void (await theirs("PUT", await rightsPath(desk, step.person, step.collection), rights));
  }
  const path = `collections/${idOf(desk, "collection", step.collection)}?recursive=true`;
  await theirs("DELETE", path);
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
    look: (page) => openSettings(page, "Users & Access"),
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
    prepare: async (page, { person, collection, role, deep }, { twice }) => {
      const card = await chooseCollection(page, person, collection);
      await card.getByRole("checkbox", { name: "Include sub-collections" }).setChecked(deep);
      await chooseRole(page, role);
      return clicking(button(card, "Grant"), twice);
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
      const card = await choosePerson(page, person);
      await card.getByRole("checkbox", { name: "Select all collections" }).check();
      await chooseRole(page, role);
      await button(card, "Grant").click();
      const sure = page.getByRole("dialog", { name: "Grant access to all collections?" });
      return clicking(button(sure, "Grant access"), twice);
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
      const card = await chooseCollection(page, person, collection);
      return clicking(button(card, "Remove collection access"), false);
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
