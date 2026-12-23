import type { MultipartSet } from "../../observer/sets.ts";
import type { World } from "../../observer/world.ts";
import type { Need } from "../act.ts";
import type { DomainOf, Situation } from "../domains.ts";
import { artifact } from "../files.ts";
import { wayTo as wayInLibrary } from "../library/domain.ts";
import { inside, NOUNS, TAGS } from "../library/steps.ts";
import { setActs } from "./acts.ts";
import type { SetStep, SetSteps } from "./steps.ts";

const FEW = 3;

const alone = <Entry extends { name: string }>(entries: Entry[]): Entry[] =>
  entries.filter(({ name }) => entries.filter((one) => one.name === name).length === 1);

const usable = ({ models }: World) => alone(models).filter(({ id }) => id !== null);

function addition(models: string[], collection: string | null, serial: number): SetStep[] {
  const set = `${NOUNS[serial % NOUNS.length]} set ${serial}`;
  const description = `Glue it at step ${serial}`;
  return models.length ? [{ act: "new-set", set, collection, description, models }] : [];
}

/** A new set of one to three Models, beginning with each of them. */
function additions(world: World, collection: string | null, serial: number): SetStep[] {
  const models = usable(world).map(({ name }) => name);
  return models.flatMap((_name, first) => {
    const turned = [...models.slice(first), ...models.slice(0, first)];
    return addition(turned.slice(0, 1 + (first % FEW)), collection, serial);
  });
}

const words = ({ name: set }: MultipartSet, serial: number): SetStep[] => [
  { act: "rename-set", set, to: `kit ${serial}` },
  { act: "describe-set", set, text: `Changed at step ${serial}` },
];

function composing(world: World, set: MultipartSet, serial: number): SetStep[] {
  const { name, parts } = set;
  const held = parts.flatMap(({ choices }) => choices);
  const free = usable(world).filter(({ id }) => id !== null && !held.includes(id));
  return [
    ...free.map((model) => ({
      act: "add-part" as const,
      set: name,
      model: model.name,
      part: `piece ${serial}`,
    })),
    ...free.slice(0, 1).flatMap((model) =>
      parts.map((part) => ({
        act: "add-variant" as const,
        set: name,
        model: model.name,
        part: part.name,
      })),
    ),
    ...parts.map((part) => ({ act: "remove-part" as const, set: name, part: part.name })),
    ...parts.slice(1).map((part) => ({ act: "raise-part" as const, set: name, part: part.name })),
    ...parts.map((part) => ({
      act: "count-part" as const,
      set: name,
      part: part.name,
      quantity: part.quantity + 1 + (serial % FEW),
    })),
  ];
}

function onPage(world: World, set: MultipartSet, serial: number): SetStep[] {
  const { name, collection, cover, parts } = set;
  const trash: SetStep = { act: "trash-set", set: name, collection };
  if (!parts.length) return [...composing(world, set, serial), trash];
  return [
    ...words(set, serial),
    ...composing(world, set, serial),
    { act: "cover-set", set: name, image: artifact(`cover ${serial}.png`) },
    ...(cover === null ? [] : [{ act: "uncover-set" as const, set: name }]),
    trash,
  ];
}

const moves = ({ collections }: World, { name, collection: from }: MultipartSet): SetStep[] =>
  [null, ...collections]
    .filter((path) => path !== from)
    .map((to) => ({ act: "move-set", set: name, from, to }));

function onCards(world: World, collection: string | null, serial: number): SetStep[] {
  const listed = alone(world.sets ?? []).filter((set) => set.collection === collection);
  return [
    ...additions(world, collection, serial),
    ...listed.flatMap((set): SetStep[] => [
      ...TAGS.filter((tag) => !set.tags.includes(tag)).map((tag) => ({
        act: "tag-set" as const,
        set: set.name,
        collection,
        tag,
      })),
      { act: "star-set", set: set.name, collection, on: !set.favorite },
      ...moves(world, set),
    ]),
  ];
}

const opened = ({ sets = [] }: World, { place }: Pick<Situation, "place">) =>
  place.page === "set" ? alone(sets).find(({ name }) => name === place.set) : undefined;

function needs(step: SetStep, { sets = [], trashedSets = [] }: World): Need[] {
  const home = [...sets, ...trashedSets].find(({ name }) => name === step.set)?.collection ?? null;
  if (step.act === "open-set") return [];
  if (step.act === "new-set") return [{ collection: step.collection, role: "edit" }];
  if (step.act === "star-set") return [{ collection: home, role: "view" }];
  const own: Need = { collection: home, role: "edit" };
  return step.act === "move-set" ? [own, { collection: step.to, role: "edit" }] : [own];
}

/** Multipart sets, which group Models without holding them. */
export const sets: DomainOf<SetSteps> = {
  acts: setActs,
  doors: () => [],
  looks: ({ world, place }) =>
    place.page === "library" && !place.filtered
      ? alone(world.sets ?? [])
          .filter(({ collection }) => collection === place.collection)
          .map(({ name, collection }) => ({ act: "open-set", set: name, collection }))
      : [],
  changes: ({ world, place, serial }) => {
    if (place.page === "library" && !place.filtered)
      return onCards(world, place.collection, serial);
    if (place.page === "trash")
      return alone(world.trashedSets ?? []).flatMap(({ name: set }) => [
        { act: "restore-set" as const, set },
        { act: "purge-set" as const, set },
      ]);
    const set = opened(world, { place });
    return set ? onPage(world, set, serial) : [];
  },
  theirs: ({ whole, place, serial }) => {
    const open = place.page === "set" ? place.set : null;
    return [
      ...[null, ...whole.collections].flatMap((collection) =>
        addition(
          usable(whole).map(({ name }) => name),
          collection,
          serial,
        ),
      ),
      ...alone(whole.sets ?? []).flatMap((set): SetStep[] => [
        ...words(set, serial),
        ...moves(whole, set).slice(0, 1),
        ...(set.name === open
          ? []
          : [{ act: "trash-set" as const, set: set.name, collection: set.collection }]),
      ]),
      ...alone(whole.trashedSets ?? []).map(({ name }) => ({
        act: "restore-set" as const,
        set: name,
      })),
    ];
  },
  needs: (step, world) => ("set" in step ? needs(step, world) : []),
  placeAt: ({ pathname }, { sets: stored = [] }) => {
    const id = /^\/multipart-models\/(\d+)$/.exec(pathname)?.[1];
    const set = stored.find((one) => String(one.id) === id);
    return set ? { page: "set", set: set.name } : null;
  },
  wayTo: (place, before) => {
    if (place.page !== "set") return null;
    const collection = before.homeOf(place.set) || null;
    return [
      ...(wayInLibrary(inside(collection), before) ?? []),
      { act: "open-set", set: place.set, collection },
    ];
  },
  stateOf: (situation) => {
    const { world } = situation;
    const set = opened(world, situation);
    const few = (count: number) => Math.min(count, FEW);
    return [
      set
        ? [
            few(set.parts.length),
            set.cover !== null,
            set.parts.some((part) => part.choices.length > 1),
          ]
        : null,
      few(world.sets?.length ?? 0),
      few(world.trashedSets?.length ?? 0),
    ];
  },
  drafts: () => [],
  putAway: async () => undefined,
  stock: async () => undefined,
  before: () => [],
};
