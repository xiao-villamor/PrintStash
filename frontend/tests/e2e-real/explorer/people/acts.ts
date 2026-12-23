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

type Overstep = PeopleSteps["overstep"];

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
