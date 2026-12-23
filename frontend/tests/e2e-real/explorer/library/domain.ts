import type { World } from "../../observer/world.ts";
import type { Before } from "../act.ts";
import type { DomainOf, Situation } from "../domains.ts";
import { changesInLibrary, collectionActs } from "./collections.ts";
import { coverActs, coversOfCollections, coversOfModel } from "./covers.ts";
import { holdsSets } from "../sets/holds.ts";
import { doors, looks, looksAt } from "./looks.ts";
import { changesOfModel, modelActs } from "./models.ts";
import { collectionName, stopSelecting, title } from "./page.ts";
import { changesOfFiles, revisionActs } from "./revisions.ts";
import { changesOfSeveral, changesOfSeveralInTrash, severalActs } from "./several.ts";
import { needsOf } from "./rights.ts";
import { isTop, type LibraryStep, type LibrarySteps } from "./steps.ts";
import { deletedIn, stock } from "./stock.ts";
import { changesInTrash, known, trashActs } from "./trash.ts";
import { changesOfViews, viewActs } from "./views.ts";

const leavesSets =
  (whole: World) =>
  (step: LibraryStep): boolean => {
    const taken =
      step.act === "delete-collection"
        ? [step.collection]
        : step.act === "delete-several"
          ? step.collections
          : [];
    return !taken.some((collection) => holdsSets(whole, collection));
  };

function changes(situation: Situation): LibraryStep[] {
  const { world, place, serial } = situation;
  if (place.page === "library" && !place.filtered)
    return [
      ...changesInLibrary(world, place.collection, serial),
      ...changesOfSeveral(world, place.collection, serial),
      ...changesOfViews(situation),
      ...coversOfCollections(world, place.collection, serial),
    ].filter(leavesSets(situation.whole));
  if (place.page === "model")
    return [
      ...changesOfModel(world, place.model, serial),
      ...changesOfFiles(world, place.model, serial),
      ...coversOfModel(world, place.model, serial),
    ];
  if (place.page !== "trash") return [];
  return [
    ...changesInTrash(world),
    ...changesOfSeveralInTrash(known(world).map(({ name }) => name)),
  ];
}

function theirs({ whole: world, place, serial }: Situation): LibraryStep[] {
  const open = place.page === "model" ? place.model : null;
  const here =
    place.page === "library"
      ? place.collection
      : world.models.find(({ name }) => name === open)?.collection;
  return [
    ...world.models.flatMap(({ name }) =>
      changesOfModel(world, name, serial).filter(({ act }) => act !== "delete" || name !== open),
    ),
    ...known(world).map(({ name }) => ({ act: "restore" as const, model: name })),
    { act: "create-collection", collection: `shelf ${serial}`, taken: false },
    ...world.collections
      .filter((path) => isTop(path) && here?.split("/")[0] !== path)
      .map((collection) => ({ act: "delete-collection" as const, collection }))
      .filter(leavesSets(world)),
  ];
}

function toCollection(collection: string | null): LibraryStep[] {
  const names = collection?.split("/") ?? [];
  return [
    { act: "open-library" },
    ...names.map((_name, at) => ({
      act: "open-collection" as const,
      collection: names.slice(0, at + 1).join("/"),
    })),
  ];
}

/** The steps to a page of the Library from any other page. */
export function wayTo(place: Situation["place"], { homeOf }: Before): LibraryStep[] | null {
  if (place.page === "trash") return [{ act: "open-trash" }];
  if (place.page === "library") return toCollection(place.collection);
  if (place.page !== "model") return null;
  return [...toCollection(homeOf(place.model) || null), { act: "open-model", model: place.model }];
}

const few = (count: number) => Math.min(count, 4);

function modelState(world: World, place: Situation["place"]) {
  const model =
    place.page === "model" ? world.models.find(({ name }) => name === place.model) : undefined;
  return (
    model && [
      Boolean(model.description),
      model.tags.length,
      model.favorite,
      model.collection?.split("/").length ?? 0,
      model.files.length,
    ]
  );
}

/** The Library, the page of a Model and Trash. */
export const library: DomainOf<LibrarySteps> = {
  acts: {
    ...looks,
    ...collectionActs,
    ...coverActs,
    ...modelActs,
    ...revisionActs,
    ...severalActs,
    ...trashActs,
    ...viewActs,
  },
  doors,
  looks: looksAt,
  changes,
  theirs,
  needs: needsOf,
  owes: () => [],
  placeAt: ({ pathname, searchParams }, { models, collections }) => {
    const id = /^\/models\/(\d+)$/.exec(pathname)?.[1];
    const model = models.find((entry) => String(entry.id) === id);
    if (model) return { page: "model", model: model.name };
    if (pathname === "/settings" && searchParams.get("section") === "trash")
      return { page: "trash" };
    if (pathname !== "/" || searchParams.get("v") === "docs") return null;
    const asked = searchParams.get("c");
    const collection = collections.find((entry) => entry.address === asked);
    if (asked !== null && !collection) return null;
    const filtered = searchParams.get("favorites") === "true" || searchParams.has("q");
    return { page: "library", collection: collection?.path ?? null, filtered };
  },
  wayTo,
  stateOf: ({ world, place }) => [
    place.page === "library" ? [place.collection?.split("/").length, place.filtered] : [],
    modelState(world, place),
    few(world.models.length),
    few(world.models.filter(({ collection }) => collection !== null).length),
    few(world.trash.length),
    few(world.collections.length),
    few(world.trashedCollections.length),
    few(world.models.flatMap(({ kept }) => kept?.trashedFiles ?? []).length),
  ],
  drafts: (page) => [title(page), collectionName(page)],
  putAway: stopSelecting,
  stock,
  before: deletedIn,
  given: () => [],
};
