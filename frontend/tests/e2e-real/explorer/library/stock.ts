import { setTimeout as pause } from "node:timers/promises";
import type { Call, StartState } from "../act.ts";
import { contentOf } from "../files.ts";
import { parentOf } from "../names.ts";
import { editModel, type Change } from "./desk.ts";
import type { LibraryStep } from "./steps.ts";

const DEADLINE_MS = 60_000;
const POLL_MS = 50;

type Model = {
  model: string;
  collection: string | null;
  files: string[];
  set: Change;
};
const model = (name: string, collection: string | null, more: Partial<Model> = {}): Model => ({
  model: name,
  collection,
  files: [`${name}.gcode`],
  set: {},
  ...more,
});
const USED: Model = model("anvil", null, {
  files: ["anvil.stl", "anvil.gcode"],
  set: { description: "Heavy, print slowly", tags: ["petg", "spare"] },
});
type Stock = { collections: string[]; models: Model[]; deleted: LibraryStep[] };
const STOCK = {
  empty: { collections: [], models: [], deleted: [] },
  stocked: {
    collections: ["tools", "spares"],
    models: [model("anvil", null), model("clamp", "tools"), model("wedge", "spares")],
    deleted: [],
  },
  "lived-in": {
    collections: ["tools", "spares", "attic", "tools/small"],
    models: [USED, model("clamp", "tools"), model("wedge", "tools/small"), model("bolt", null)],
    deleted: [
      { act: "delete", model: "bolt" },
      { act: "delete-collection", collection: "attic" },
    ],
  },
} satisfies Record<string, Stock>;
const HELD = {
  ...STOCK,
  workshop: STOCK.stocked,
  busy: STOCK.stocked,
} satisfies Record<StartState, Stock>;

/** What the colleague deletes before a journey begins. */
export const deletedIn = (start: StartState): LibraryStep[] => HELD[start].deleted;

const bytes = (file: string) => {
  const form = new FormData();
  form.set("file", new Blob([new Uint8Array(contentOf(file))]), file);
  return form;
};

async function upload(call: Call, { model: name, collection, files }: Model): Promise<number> {
  const [first, ...revisions] = files;
  const form = bytes(first);
  form.set("model_name", name);
  if (collection) form.set("collection", collection);
  const path = first.endsWith(".stl") ? "ingest/model" : "ingest/orca";
  const { job_id: job } = await (await call("POST", path, form)).json();
  const deadline = performance.now() + DEADLINE_MS;
  for (;;) {
    const { state, model_id: id } = await (await call("GET", `jobs/${job}`)).json();
    if (state === "failed" || performance.now() > deadline)
      throw new Error(`The upload of ${name} is ${state}`);
    if (state !== "completed") {
      await pause(POLL_MS);
      continue;
    }
    for (const file of revisions) await call("POST", `models/${id}/gcode-revisions`, bytes(file));
    return id;
  }
}

/** Fill an empty Library. */
export async function stock(call: Call, start: StartState): Promise<void> {
  const { collections, models } = HELD[start];
  const made = new Map<string, number>();
  for (const path of collections) {
    const parent = made.get(parentOf(path));
    const name = path.slice(path.lastIndexOf("/") + 1);
    const answer = await call("POST", "collections", JSON.stringify({ name, parent_id: parent }));
    made.set(path, (await answer.json()).id);
  }
  await Promise.all(
    models.map(async (one) => {
      const id = await upload(call, one);
      if (Object.keys(one.set).length) await editModel(call, id, one.set);
    }),
  );
}
