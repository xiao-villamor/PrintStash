import type { Doc, Shelf, World } from "../../observer/world.ts";
import type { DomainOf, Situation } from "../domains.ts";
import { artifact } from "../files.ts";
import { wayTo as wayInLibrary } from "../library/domain.ts";
import { inside } from "../library/steps.ts";
import { documentActs, shelfOf, shelvesIn } from "./acts.ts";
import type { DocumentStep, DocumentSteps } from "./steps.ts";

const FILES = ["txt", "xlsx", "png"];

const alone = (documents: Doc[]) =>
  documents.filter(({ name }) => documents.filter((one) => one.name === name).length === 1);

const isWritten = ({ holds }: Doc) => holds === "text";

function additions(shelf: Shelf, serial: number): DocumentStep[] {
  const file = `sheet ${serial}`;
  return [
    {
      act: "write-document",
      ...shelf,
      document: `guide ${serial}`,
      text: `Oil the parts at step ${serial}`,
    },
    {
      act: "attach-file",
      ...shelf,
      document: file,
      file: artifact(`${file}.${FILES[serial % FILES.length]}`),
    },
  ];
}

const edits = (shelf: Shelf, { name: document }: Doc, serial: number): DocumentStep[] => [
  { act: "edit-document", ...shelf, document, text: `Changed at step ${serial}` },
  { act: "rename-document", ...shelf, document, to: `notes ${serial}` },
];

const withImage = (shelf: Shelf, { name: document, content }: Doc, serial: number) => ({
  act: "add-image" as const,
  ...shelf,
  document,
  text: content,
  image: artifact(`photo ${serial}.png`),
});

const deletions = (shelf: Shelf, documents: Doc[]): DocumentStep[] =>
  alone(documents).map(({ name: document }) => ({ act: "trash-document", ...shelf, document }));

/** The shelf that an open page lists, of a Model or of a collection with all that is in it. */
function openShelves(world: World, place: Situation["place"]) {
  const shelves = shelvesIn(world);
  if (place.page === "model")
    return shelves.filter(({ shelf }) => "model" in shelf && shelf.model === place.model);
  if (place.page !== "documents") return [];
  const { collection } = place;
  return shelves.filter(
    ({ shelf }) =>
      "collection" in shelf &&
      (collection === null || `${shelf.collection}/`.startsWith(`${collection}/`)),
  );
}

function opened(world: World, name: string) {
  const all = shelvesIn(world).flatMap(({ shelf, kept }) =>
    kept.map((document) => ({ shelf, document })),
  );
  const found = all.filter(({ document }) => document.name === name);
  return found.length === 1 && isWritten(found[0].document) ? found[0] : null;
}

const mainShelf = (place: Situation["place"]): Shelf | null => {
  if (place.page === "model") return { model: place.model };
  return place.page === "documents" ? { collection: place.collection } : null;
};

/** Documents, of a collection and of a Model. */
export const documents: DomainOf<DocumentSteps> = {
  acts: documentActs,
  doors: () => [],
  looks: ({ world, place }) => {
    if (place.page === "library" && !place.filtered)
      return [{ act: "open-documents", collection: place.collection }];
    const entries = openShelves(world, place).flatMap(({ shelf, kept }) =>
      kept
        .filter((one) => place.page === "documents" || isWritten(one))
        .map((one) => ({ shelf, one })),
    );
    const isAlone = (name: string) => entries.filter(({ one }) => one.name === name).length === 1;
    return [
      ...(place.page === "documents"
        ? [{ act: "show-models" as const, collection: place.collection }]
        : []),
      ...(place.page === "model" ? [{ act: "open-attachments" as const, model: place.model }] : []),
      ...entries
        .filter(({ one }) => isAlone(one.name))
        .map(({ shelf, one }) => ({
          act: "open-document" as const,
          ...shelf,
          document: one.name,
        })),
    ];
  },
  changes: ({ world, place, serial }) => {
    if (place.page === "document") {
      const found = opened(world, place.document);
      if (!found) return [];
      const { shelf, document } = found;
      return [...edits(shelf, document, serial), withImage(shelf, document, serial)];
    }
    const main = mainShelf(place);
    const listed = openShelves(world, place);
    const names = listed.flatMap(({ kept }) => kept.map(({ name }) => name));
    const isAlone = (name: string) => names.filter((one) => one === name).length === 1;
    return [
      ...(main ? additions(main, serial) : []),
      ...listed.flatMap(({ shelf, kept }) =>
        deletions(
          shelf,
          kept.filter(({ name }) => isAlone(name)),
        ),
      ),
    ];
  },
  theirs: ({ whole, place, serial }) => {
    const open = place.page === "document" ? place.document : null;
    return shelvesIn(whole).flatMap(({ shelf, kept, trashed }): DocumentStep[] => [
      ...additions(shelf, serial).slice(0, 1),
      ...alone(kept)
        .filter(isWritten)
        .flatMap((one) => edits(shelf, one, serial)),
      ...deletions(
        shelf,
        kept.filter(({ name }) => name !== open),
      ),
      ...alone(trashed).flatMap(({ name: document }) => [
        { act: "restore-document" as const, ...shelf, document },
        { act: "purge-document" as const, ...shelf, document },
      ]),
    ]);
  },
  needs: (step, world) => {
    if (!("document" in step)) return [];
    const shelf = shelfOf(step);
    const collection =
      "model" in shelf
        ? (world.models.find(({ name }) => name === shelf.model)?.collection ?? null)
        : shelf.collection;
    return [{ collection, role: "edit" }];
  },
  placeAt: ({ pathname, searchParams }, { collections, documents: stored = [] }) => {
    const id = /^\/documents\/(\d+)$/.exec(pathname)?.[1];
    const document = stored.find((one) => String(one.id) === id);
    if (document) return { page: "document", document: document.name };
    if (pathname !== "/" || searchParams.get("v") !== "docs") return null;
    const asked = searchParams.get("c");
    const collection = collections.find(({ address }) => address === asked);
    return asked !== null && !collection
      ? null
      : { page: "documents", collection: collection?.path ?? null };
  },
  wayTo: (place, before) => {
    if (place.page !== "documents") return null;
    const { collection } = place;
    return [
      ...(wayInLibrary(inside(collection), before) ?? []),
      { act: "open-documents", collection },
    ];
  },
  stateOf: ({ world, place }) => {
    const count = (documents: Doc[]) => Math.min(documents.length, 3);
    const shelves = shelvesIn(world);
    return [
      place.page === "document" ? (opened(world, place.document)?.document.holds ?? null) : null,
      count(shelves.flatMap(({ kept }) => kept)),
      count(shelves.flatMap(({ trashed }) => trashed)),
    ];
  },
  drafts: () => [],
  putAway: async () => undefined,
  stock: async () => undefined,
  before: () => [],
};
