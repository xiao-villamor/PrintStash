import { sha256 } from "../observer/api.ts";
import type { Artifact, Details, Intent, Outcome, World } from "../observer/world.ts";

/**
 * What goes wrong around a step, apart from the product. `overtaken` is a colleague who changes
 * the same Model after its user opened the edit and before they save it.
 */
export type Trouble = "slow" | "double" | "answer-lost" | "request-lost" | "refused" | "overtaken";

type Upload = {
  act: "upload";
  model: string;
  collection: string | null;
  files: Artifact[];
};
/** A step without anything going wrong around it. */
export type Bare =
  | { act: "open-library" }
  | { act: "open-collection"; collection: string }
  | { act: "open-model"; model: string }
  | { act: "open-trash" }
  | { act: "search"; text: string }
  | { act: "find"; text: string }
  | { act: "filter-favorites" }
  | { act: "clear-filters" }
  | { act: "back" }
  | { act: "forward" }
  | { act: "reload" }
  | { act: "open-tab" }
  | { act: "switch-tab" }
  | { act: "sign-in-again" }
  | { act: "abandon-edit"; model: string }
  | { act: "create-collection"; collection: string; taken: boolean }
  | { act: "rename-collection"; collection: string; to: string }
  | { act: "delete-collection"; collection: string }
  | { act: "restore-collection"; collection: string }
  | { act: "purge-collection"; collection: string }
  | Upload
  | { act: "rename"; model: string; to: string }
  | { act: "describe"; model: string; text: string }
  | { act: "tag"; model: string; tags: string[]; tag: string }
  | { act: "favorite"; model: string; on: boolean }
  | { act: "move"; model: string; from: string | null; to: string | null }
  | { act: "delete"; model: string }
  | { act: "restore"; model: string }
  | { act: "purge"; model: string };

/** One thing a user or their colleague does, as plain data that can be stored and done again. */
export type Step = (Bare | { act: "repeat" | "colleague"; step: Bare }) & { trouble?: Trouble };
export type Act = Step["act"];

/** What the user has in front of them. `elsewhere` is a page without steps of its own. */
export type Place =
  | { page: "library"; collection: string | null; filtered: boolean }
  | { page: "model"; model: string }
  | { page: "trash" }
  | { page: "elsewhere" };

/**
 * What a step depends on. `serial` grows with every step, so that new names are new. `lost` is
 * the last step, if its answer was lost and the user can do it again.
 */
export type Situation = {
  world: World;
  place: Place;
  tabs: number;
  back: boolean;
  forward: boolean;
  serial: number;
  lost: Step | null;
};

/** A step the user could do now, and how likely it should be. */
export type Offer = { step: Step; weight: number };

/** Every act a journey can contain, with its weight. An act with several steps shares it. */
export const WEIGHTS = {
  "open-library": 5,
  "open-collection": 6,
  "open-model": 10,
  "open-trash": 5,
  search: 1,
  find: 1,
  "filter-favorites": 1,
  "clear-filters": 4,
  back: 3,
  forward: 3,
  reload: 2,
  "open-tab": 1,
  "switch-tab": 4,
  "sign-in-again": 1,
  "abandon-edit": 1,
  "create-collection": 4,
  "rename-collection": 5,
  "delete-collection": 3,
  "restore-collection": 6,
  "purge-collection": 2,
  upload: 6,
  rename: 7,
  describe: 7,
  tag: 7,
  favorite: 6,
  move: 8,
  delete: 3,
  restore: 6,
  purge: 3,
  repeat: 25,
  colleague: 1.5,
} satisfies Record<Act, number>;
/** The acts that change nothing, however they end. */
export const LOOKS: ReadonlySet<string> = new Set<Act>([
  "open-library",
  "open-collection",
  "open-model",
  "open-trash",
  "search",
  "find",
  "filter-favorites",
  "clear-filters",
  "back",
  "forward",
  "reload",
  "open-tab",
  "switch-tab",
  "sign-in-again",
  "abandon-edit",
]);
const TROUBLE: [Trouble, number][] = [
  ["slow", 0.12],
  ["double", 0.12],
  ["answer-lost", 0.12],
  ["request-lost", 0.06],
  ["refused", 0.08],
  ["overtaken", 0.08],
];
const OVERTAKEN: ReadonlySet<string> = new Set<Act>([
  "rename",
  "describe",
  "tag",
  "favorite",
  "move",
]);
const COLLEAGUE: Act[] = [
  "rename",
  "describe",
  "tag",
  "favorite",
  "move",
  "delete",
  "restore",
  "create-collection",
  "delete-collection",
];
const REPEATABLE = new Set<Act>(["create-collection", "upload", "describe", "move"]);
const NOUNS = ["hinge", "Bracket mk", "gear, small", "lid (left)", "Soporte ñ"];
const TAGS = ["petg", "spare", "draft"];

const top = (path: string) => !path.includes("/");
const childOf = (path: string, parent: string | null) =>
  parent === null ? top(path) : path.startsWith(`${parent}/`) && top(path.slice(parent.length + 1));
function looks({ world, place, tabs, back, forward, serial }: Situation): Bare[] {
  const here = place.page === "library" ? place.collection : null;
  const listed = place.page === "library" && !place.filtered;
  return [
    { act: "open-library" },
    { act: "open-trash" },
    { act: "reload" },
    ...(back ? [{ act: "back" as const }] : []),
    ...(forward ? [{ act: "forward" as const }] : []),
    ...(tabs < 2 ? [{ act: "open-tab" as const }] : [{ act: "switch-tab" as const }]),
    ...(tabs < 2 ? [{ act: "sign-in-again" as const }] : []),
    { act: "search", text: NOUNS[serial % NOUNS.length] },
    ...(listed || place.page === "model"
      ? world.collections
          .filter((path) => (top(path) || (listed && childOf(path, here))) && path !== here)
          .map((collection) => ({ act: "open-collection" as const, collection }))
      : []),
    ...(listed
      ? [
          ...world.models
            .filter(({ collection }) => collection === here)
            .map(({ name }) => ({ act: "open-model" as const, model: name })),
          { act: "find" as const, text: NOUNS[serial % NOUNS.length] },
          { act: "filter-favorites" as const },
        ]
      : []),
    ...(place.page === "library" && place.filtered ? [{ act: "clear-filters" as const }] : []),
    ...(place.page === "model" ? [{ act: "abandon-edit" as const, model: place.model }] : []),
  ];
}

/** The bytes of a file the user has, which depend only on its name. */
export function contentOf(file: string): Buffer {
  const lines = file.endsWith(".stl")
    ? [
        `solid ${file}`,
        "facet normal 0 0 1",
        "outer loop",
        "vertex 0 0 0",
        "vertex 9 0 0",
        "vertex 0 9 0",
        "endloop",
        "endfacet",
        `endsolid ${file}`,
      ]
    : [`; ${file}`, "; filament used [g] = 6.8", "G28", "G1 Z0.2 F300"];
  return Buffer.from(`${lines.join("\n")}\n`);
}

/** A file the user has, by its name. */
export const artifact = (name: string): Artifact => ({ name, sha256: sha256(contentOf(name)) });

function changesInLibrary(world: World, here: string | null, serial: number): Bare[] {
  const within = here === null ? "" : `${here}/`;
  const siblings = world.collections.filter((path) => childOf(path, here));
  const model = `${NOUNS[serial % NOUNS.length]} ${serial}`;
  const held = world.models.flatMap(({ files }) =>
    files.filter(({ name }) => name.endsWith(".gcode")),
  );
  return [
    { act: "create-collection", collection: `${within}shelf ${serial}`, taken: false },
    ...siblings
      .slice(0, 1)
      .map((collection) => ({ act: "create-collection" as const, collection, taken: true })),
    { act: "upload", model, collection: here, files: [artifact(`${model}.gcode`)] },
    {
      act: "upload",
      model,
      collection: here,
      files: [artifact(`${model}.gcode`), artifact(`${model}.stl`)],
    },
    ...held
      .slice(0, 2)
      .map((file) => ({ act: "upload" as const, model, collection: here, files: [file] })),
    ...(here === null
      ? []
      : [{ act: "rename-collection" as const, collection: here, to: `shelf ${serial}` }]),
    ...world.collections
      .filter(top)
      .map((collection) => ({ act: "delete-collection" as const, collection })),
  ];
}

function changesOfModel(world: World, name: string, serial: number): Bare[] {
  const model = world.models.find((entry) => entry.name === name);
  if (!model) return [];
  const tag = TAGS.find((one) => !model.tags.includes(one));
  const targets = [null, ...world.collections].filter((path) => path !== model.collection);
  return [
    { act: "rename", model: name, to: `${NOUNS[serial % NOUNS.length]} ${serial}` },
    { act: "describe", model: name, text: `Print ${serial} of these` },
    ...(tag === undefined ? [] : [{ act: "tag" as const, model: name, tags: model.tags, tag }]),
    { act: "favorite", model: name, on: !model.favorite },
    ...targets.map((to) => ({ act: "move" as const, model: name, from: model.collection, to })),
    { act: "delete", model: name },
  ];
}

const changesInTrash = ({ trash, trashedCollections, collections }: World): Bare[] => [
  ...trash
    .filter(({ contents }) => contents !== null)
    .flatMap(({ name }) => [
      { act: "restore" as const, model: name },
      { act: "purge" as const, model: name },
    ]),
  ...trashedCollections
    .filter(({ collection }) => top(collection) && !collections.includes(collection))
    .flatMap(({ collection }) => [
      { act: "restore-collection" as const, collection },
      { act: "purge-collection" as const, collection },
    ]),
];

function changes({ world, place, serial }: Situation): Bare[] {
  if (place.page === "library" && !place.filtered)
    return changesInLibrary(world, place.collection, serial);
  if (place.page === "model") return changesOfModel(world, place.model, serial);
  return place.page === "trash" ? changesInTrash(world) : [];
}

const troublesOf = (act: string) =>
  TROUBLE.filter(
    ([trouble]) =>
      !(trouble === "double" && act === "favorite") &&
      (trouble !== "overtaken" || OVERTAKEN.has(act)),
  );

const troubled = (step: Bare, weight: number): Offer[] => {
  const taken = step.act === "create-collection" && step.taken;
  const usual = troublesOf(step.act).filter(([trouble]) => !taken || trouble === "slow");
  const rest = 1 - usual.reduce((sum, [, share]) => sum + share, 0);
  return [
    { step, weight: weight * rest },
    ...usual.map(([trouble, share]) => ({ step: { ...step, trouble }, weight: weight * share })),
  ];
};

function byColleague({ world, place, serial }: Situation): Bare[] {
  const open = place.page === "model" ? place.model : null;
  const here =
    place.page === "library"
      ? place.collection
      : world.models.find(({ name }) => name === open)?.collection;
  return [
    ...world.models.flatMap(({ name }) =>
      changesOfModel(world, name, serial).filter(({ act }) => act !== "delete" || name !== open),
    ),
    ...world.trash
      .filter(({ contents }) => contents !== null)
      .map(({ name }) => ({ act: "restore" as const, model: name })),
    { act: "create-collection", collection: `shelf ${serial}`, taken: false },
    ...world.collections
      .filter((path) => top(path) && here?.split("/")[0] !== path)
      .map((collection) => ({ act: "delete-collection" as const, collection })),
  ];
}

/** The page a step leads to, if the step alone decides it. */
export function destinationOf(step: Step): Place | null {
  switch (step.act) {
    case "open-library":
      return { page: "library", collection: null, filtered: false };
    case "open-collection":
      return { page: "library", collection: step.collection, filtered: false };
    case "open-model":
      return { page: "model", model: step.model };
    case "open-trash":
      return { page: "trash" };
    default:
      return null;
  }
}

/** A name for what a step tries, whatever it is done to: the act, who does it and the trouble. */
export function trialOf(step: Step): string {
  const act = "step" in step ? `${step.act} ${step.step.act}` : step.act;
  return step.trouble ? `${act}, ${step.trouble}` : act;
}

/** Every trial there is. */
export const TRIALS: string[] = Object.keys(WEIGHTS).flatMap((act) => {
  if (act === "repeat") return [...REPEATABLE].map((one) => `repeat ${one}`);
  if (act === "colleague") return COLLEAGUE.map((one) => `colleague ${one}`);
  if (LOOKS.has(act)) return [act];
  return [act, ...troublesOf(act).map(([trouble]) => `${act}, ${trouble}`)];
});

const CREATES = new Set<Act>(["create-collection", "upload"]);
const targetOf = (step: Step): string | null => {
  if ("step" in step) return targetOf(step.step);
  if (CREATES.has(step.act)) return null;
  return "model" in step ? step.model : "collection" in step ? step.collection : null;
};

/**
 * Whether the user could do a step now. The product is not to blame for a step on something
 * that is not there, as in a sequence with some of its steps left out.
 */
export const isOffered = (offers: Offer[], step: Step): boolean =>
  offers.some(
    ({ step: one }) =>
      one.act === step.act &&
      ("step" in one ? one.step.act : null) === ("step" in step ? step.step.act : null) &&
      targetOf(one) === targetOf(step),
  );

const namesIn = (step: Step): string[] => {
  if ("step" in step) return namesIn(step.step);
  const renamed = "to" in step && step.act !== "move" ? [step.to ?? ""] : [];
  if ("model" in step) return [step.model, ...renamed];
  return "collection" in step ? [step.collection, ...renamed] : [];
};

/** Whether two steps are about the same Model or collection. */
export const sharesTarget = (one: Step, other: Step): boolean =>
  namesIn(one).some((name) => namesIn(other).includes(name));

/**
 * Every step the user could do now, in a stable order, with its weight.
 *
 * It knows only what the observer knows and which page is open. The colleague is offered any
 * change except to delete what the user has open. A generator picks one, and
 * needs to know nothing else about the product.
 */
export function offersFor(situation: Situation): Offer[] {
  const shared = (steps: Bare[], spread: (step: Bare, weight: number) => Offer[]) =>
    steps.flatMap((step) => {
      const alike = steps.filter(({ act }) => act === step.act).length;
      return spread(step, WEIGHTS[step.act] / alike);
    });
  const { lost } = situation;
  const again: Offer[] = [];
  if (lost && !("step" in lost) && REPEATABLE.has(lost.act)) {
    const { trouble: _trouble, ...step } = lost;
    again.push({ step: { act: "repeat", step }, weight: WEIGHTS.repeat });
  }
  return [
    ...again,
    ...shared(looks(situation), (step, weight) => [{ step, weight }]),
    ...shared(changes(situation), troubled),
    ...byColleague(situation).map((step, _, all) => ({
      step: { act: "colleague" as const, step },
      weight: WEIGHTS.colleague / all.length,
    })),
  ];
}

/** The offer at a fraction between 0 and 1 of the total weight. */
export function pick(offers: Offer[], fraction: number): Step {
  let left = fraction * offers.reduce((sum, { weight }) => sum + weight, 0);
  for (const { step, weight } of offers) {
    left -= weight;
    if (left < 0) return step;
  }
  const last = offers.at(-1);
  if (!last) throw new Error("There is nothing to do");
  return last.step;
}

const plain = { description: "", tags: [], favorite: false };

/** What a step asks of the product, in the words of the observer. */
export function intentOf(step: Step): Intent {
  switch (step.act) {
    case "create-collection":
      return { do: "create-collection", collection: step.collection };
    case "rename-collection":
      return { do: "rename-collection", collection: step.collection, to: step.to };
    case "delete-collection":
    case "restore-collection":
    case "purge-collection":
      return { do: step.act, collection: step.collection };
    case "upload": {
      const details: Details = { ...plain, name: step.model, collection: step.collection };
      return { do: "add-model", details, files: step.files };
    }
    case "rename":
      return { do: "edit", models: [step.model], set: { name: step.to } };
    case "describe":
      return { do: "edit", models: [step.model], set: { description: step.text } };
    case "tag":
      return { do: "edit", models: [step.model], set: { tags: [...step.tags, step.tag] } };
    case "favorite":
      return { do: "edit", models: [step.model], set: { favorite: step.on } };
    case "move":
      return { do: "edit", models: [step.model], set: { collection: step.to } };
    case "delete":
    case "restore":
    case "purge":
      return { do: step.act, models: [step.model] };
    case "repeat":
      return intentOf(step.step);
    case "colleague":
      return step.step.act === "favorite" ? { do: "look" } : intentOf(step.step);
    default:
      return { do: "look" };
  }
}

/** How a step ends for its user, if the product is right. */
export function outcomeOf(step: Step): Outcome {
  if (step.act === "create-collection" && step.taken) return "refused";
  if (step.trouble === "refused") return "refused";
  return step.trouble === "answer-lost" || step.trouble === "request-lost" ? "lost" : "done";
}

/** What tells one state of the Library from another, leaving names and identities out. */
export function stateOf({ world, place, tabs }: Situation): string {
  const few = (count: number) => Math.min(count, 4);
  const { page } = place;
  const inside =
    place.page === "library" ? [place.collection?.split("/").length, place.filtered] : [];
  const model =
    place.page === "model" ? world.models.find(({ name }) => name === place.model) : undefined;
  return JSON.stringify([
    page,
    inside,
    model && [
      Boolean(model.description),
      model.tags.length,
      model.favorite,
      model.collection?.split("/").length ?? 0,
      model.files.length,
    ],
    few(world.models.length),
    few(world.models.filter(({ collection }) => collection !== null).length),
    few(world.trash.length),
    few(world.collections.length),
    few(world.trashedCollections.length),
    tabs,
  ]);
}
