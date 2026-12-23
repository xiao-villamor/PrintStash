import type { World } from "../../observer/world.ts";
import type { Before } from "../act.ts";
import type { DomainOf, Situation } from "../domains.ts";
import { changesInLibrary, collectionActs } from "./collections.ts";
import { doors, looks, looksAt } from "./looks.ts";
import { changesOfModel, modelActs } from "./models.ts";
import { collectionName, title } from "./page.ts";
import { isTop, type LibraryStep, type LibrarySteps } from "./steps.ts";
import { deletedIn, stock } from "./stock.ts";
import { changesInTrash, known, trashActs } from "./trash.ts";

function changes({ world, place, serial }: Situation): LibraryStep[] {
  if (place.page === "library" && !place.filtered)
    return changesInLibrary(world, place.collection, serial);
  if (place.page === "model") return changesOfModel(world, place.model, serial);
  return place.page === "trash" ? changesInTrash(world) : [];
}

function theirs({ world, place, serial }: Situation): LibraryStep[] {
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
      .map((collection) => ({ act: "delete-collection" as const, collection })),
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

function wayTo(place: Situation["place"], { homeOf }: Before): LibraryStep[] | null {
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
  acts: { ...looks, ...collectionActs, ...modelActs, ...trashActs },
  doors,
  looks: looksAt,
  changes,
  theirs,
  placeAt: ({ pathname, searchParams }, { models, collections }) => {
    const id = /^\/models\/(\d+)$/.exec(pathname)?.[1];
    const model = models.find((entry) => String(entry.id) === id);
    if (model) return { page: "model", model: model.name };
    if (pathname === "/settings" && searchParams.get("section") === "trash")
      return { page: "trash" };
    if (pathname !== "/") return null;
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
  ],
  drafts: (page) => [title(page), collectionName(page)],
  stock,
  before: deletedIn,
};
