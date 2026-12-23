import { allows, personIn, roleIn } from "../../observer/people.ts";
import type { Person, Role, World } from "../../observer/world.ts";
import type { Call, StartState } from "../act.ts";
import type { DomainOf, Situation } from "../domains.ts";
import { isTop } from "../library/steps.ts";
import { peopleActs, personId } from "./acts.ts";
import type { PeopleStep, PeopleSteps } from "./steps.ts";

const ROLES: Role[] = ["view", "edit", "admin"];
const FIRST_GRANTS = [
  { person: "robin", collection: "tools", role: "edit" },
  { person: "robin", collection: "spares", role: "view" },
] as const;

const hasBelow = ({ grants }: Person, path: string) =>
  grants.some(({ collection }) => collection.startsWith(`${path}/`));

function rights({ whole, serial }: Situation): PeopleStep[] {
  const { people = [], collections } = whole;
  const role = ROLES[serial % ROLES.length];
  return people.flatMap((person): PeopleStep[] => {
    const { name, grants } = person;
    return [
      ...collections.map((collection) => ({
        act: "grant" as const,
        person: name,
        collection,
        role,
        deep: serial % 2 === 0 || hasBelow(person, collection),
      })),
      ...(collections.length ? [{ act: "grant-all" as const, person: name, role }] : []),
      ...grants.map(({ collection }) => ({ act: "withdraw" as const, person: name, collection })),
    ];
  });
}

const TRIES = ["rename", "delete"] as const;

/** The documents and multipart sets that a person may not change, and whose name is their own. */
function beyond({ documents = [], sets = [] }: World, { name: person, grants }: Person) {
  const mayNot = ({ collection }: { collection: string | null }) =>
    !allows(roleIn(grants, collection), "edit");
  const isAlone = <Entry extends { name: string }>(one: Entry, _at: number, all: Entry[]) =>
    all.filter(({ name }) => name === one.name).length === 1;
  return TRIES.flatMap((tries): PeopleStep[] => [
    ...documents
      .filter(isAlone)
      .filter(mayNot)
      .map(({ name, collection }) => ({
        act: "overstep" as const,
        person,
        document: name,
        collection,
        tries,
      })),
    ...sets
      .filter(isAlone)
      .filter(mayNot)
      .map(({ name }) => ({ act: "overstep" as const, person, set: name, tries })),
  ]);
}

function oversteps(world: World): PeopleStep[] {
  const { people = [], models, collections } = world;
  const isAlone = (name: string) => models.filter((model) => model.name === name).length === 1;
  return people.flatMap((one): PeopleStep[] => {
    const { name: person, grants } = one;
    return [
      ...beyond(world, one),
      ...models
        .filter(
          ({ name, collection }) => isAlone(name) && !allows(roleIn(grants, collection), "edit"),
        )
        .flatMap(({ name: model }) =>
          TRIES.map((tries) => ({
            act: "overstep" as const,
            person,
            model,
            tries,
          })),
        ),
      ...collections
        .filter((path) => isTop(path) && roleIn(grants, path) !== "admin")
        .flatMap((collection) =>
          (["delete", "raise"] as const).map((tries) => ({
            act: "overstep" as const,
            person,
            collection,
            tries,
          })),
        ),
    ];
  });
}

const few = (count: number) => Math.min(count, 3);

/** Other people, what they may do, and who of them is at the browser. */
export const people: DomainOf<PeopleSteps> = {
  acts: peopleActs,
  doors: ({ world }) => (world.person ? [] : [{ act: "open-access" }]),
  looks: ({ world, tabs }) =>
    tabs > 1
      ? []
      : [null, ...(world.people ?? []).map(({ name }) => name)]
          .filter((name) => name !== (world.person ?? null))
          .map((person) => ({ act: "come-in", person })),
  changes: (situation) =>
    situation.place.page === "access" && !situation.world.person ? rights(situation) : [],
  theirs: (situation) => [...rights(situation), ...oversteps(situation.whole)],
  needs: () => [],
  placeAt: ({ pathname, searchParams }) =>
    pathname === "/settings" && searchParams.get("section") === "access"
      ? { page: "access" }
      : null,
  wayTo: ({ page }) => (page === "access" ? [{ act: "open-access" }] : null),
  stateOf: ({ whole }) => {
    const person = personIn(whole);
    return [person !== null, ROLES.map((role) => few(rolesOf(person, role)))];
  },
  drafts: () => [],
  putAway: async () => undefined,
  stock,
  before: () => [],
};

const rolesOf = (person: Person | null, role: Role) =>
  person?.grants.filter((grant) => grant.role === role).length ?? 0;

async function stock(call: Call, _start: StartState): Promise<void> {
  const collections: { id: number; path: string }[] = await (
    await call("GET", "collections")
  ).json();
  for (const { person, collection, role } of FIRST_GRANTS) {
    const found = collections.find(({ path }) => path === collection);
    if (!found) continue;
    const path = `collections/${found.id}/permissions/${await personId(call, person)}`;
    await call("PUT", path, JSON.stringify({ role, include_descendants: true }));
  }
}
