import { setTimeout as pause } from "node:timers/promises";
import type { Installation } from "../harness/installation.ts";
import type { Stored } from "../observer/judge.ts";
import type { World } from "../observer/world.ts";
import { contentOf, type Bare, type Step } from "./offers.ts";

/** What the Library holds when a journey begins. */
export type StartState = "empty" | "stocked" | "lived-in";
export const STARTS: StartState[] = ["lived-in", "stocked", "empty"];

const PASSWORD = "Colleague-of-the-explorer-1";
const NAME = "colleague";
const DEADLINE_MS = 60_000;
const POLL_MS = 50;
const CONTRACT = { "X-PrintStash-Edit-Contract": "conditional-v1" };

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
type Stock = { collections: string[]; models: Model[]; deleted: Bare[] };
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
} satisfies Record<StartState, Stock>;

/** What was in the Library and is in Trash when a journey begins. */
export const deletedIn = (start: StartState): Bare[] => STOCK[start].deleted;

type Change = { name?: string; description?: string; tags?: string[]; collection?: string };
type Body =
  | FormData
  | Change
  | { username: string; password: string }
  | { name: string; parent_id?: number }
  | { is_superuser: boolean };

async function signedIn(api: string, username: string, password: string) {
  let token = "";
  const call = async (method: string, path: string, body?: Body, more: HeadersInit = {}) => {
    const headers = new Headers(more);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    const form = body instanceof FormData;
    if (body && !form) headers.set("Content-Type", "application/json");
    const response = await fetch(`${api}/api/v1/${path}`, {
      method,
      headers,
      body: form ? body : body && JSON.stringify(body),
    });
    if (!response.ok) throw new Error(`${method} ${path} answered ${response.status}`);
    return response;
  };
  const login = await call("POST", "auth/login", { username, password });
  token = (await login.json()).access_token;
  return call;
}
type Call = Awaited<ReturnType<typeof signedIn>>;

async function edit(call: Call, id: number, change: Change) {
  const tag = (await call("GET", `models/${id}`)).headers.get("ETag") ?? "";
  await call("PATCH", `models/${id}`, change, { "If-Match": tag, ...CONTRACT });
}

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

/**
 * A second user of the installation, who works through the public API and never looks at a page.
 *
 * `stock` fills an empty Library, `act` does one step to what is stored and `overtake` changes a
 * Model that another user is editing.
 */
export async function hireColleague({ api, admin }: Installation) {
  if (!admin) throw new Error("The colleague gets an account from the administrator");
  const owner = await signedIn(api, admin.username, admin.password);
  const hired = await owner("POST", "admin/users", { username: NAME, password: PASSWORD });
  await owner("PATCH", `admin/users/${(await hired.json()).id}`, { is_superuser: true });
  const call = await signedIn(api, NAME, PASSWORD);

  const act = async (step: Bare, { models, trash, collections }: Stored): Promise<void> => {
    const idOf = (list: { id: number; name: string }[], name: string) => {
      const found = list.find((entry) => entry.name === name);
      if (!found) throw new Error(`The colleague finds no ${name}`);
      return found.id;
    };
    const folders = collections.map(({ id, path }) => ({ id, name: path }));
    switch (step.act) {
      case "rename":
        return edit(call, idOf(models, step.model), { name: step.to });
      case "describe":
        return edit(call, idOf(models, step.model), { description: step.text });
      case "tag":
        return edit(call, idOf(models, step.model), { tags: [...step.tags, step.tag] });
      case "move": {
        const address = collections.find(({ path }) => path === step.to)?.address ?? "";
        return edit(call, idOf(models, step.model), { collection: address });
      }
      case "favorite":
        await call(step.on ? "PUT" : "DELETE", `models/${idOf(models, step.model)}/star`);
        return;
      case "delete":
        await call("DELETE", `models/${idOf(models, step.model)}`);
        return;
      case "restore":
        await call("POST", `models/${idOf(trash, step.model)}/restore`);
        return;
      case "create-collection":
        await call("POST", "collections", { name: step.collection });
        return;
      case "delete-collection":
        await call("DELETE", `collections/${idOf(folders, step.collection)}?recursive=true`);
        return;
      default:
        throw new Error(`A colleague cannot ${step.act}`);
    }
  };

  const stock = async (start: StartState): Promise<void> => {
    const { collections, models } = STOCK[start];
    const made = new Map<string, number>();
    for (const path of collections) {
      const at = path.lastIndexOf("/");
      const parent = made.get(path.slice(0, Math.max(at, 0)));
      const answer = await call("POST", "collections", {
        name: path.slice(at + 1),
        parent_id: parent,
      });
      made.set(path, (await answer.json()).id);
    }
    await Promise.all(
      models.map(async (one) => {
        const id = await upload(call, one);
        if (Object.keys(one.set).length) await edit(call, id, one.set);
      }),
    );
  };
  return { act, stock };
}

export type Colleague = Awaited<ReturnType<typeof hireColleague>>;

/** What a colleague changes in a Model while its user edits it: something the user does not. */
export function overtakingOf(step: Step, world: Pick<World, "models">): Bare | null {
  if (step.trouble !== "overtaken" || !("model" in step)) return null;
  const { model: name } = step;
  if (step.act !== "describe") return { act: "describe", model: name, text: "By a colleague" };
  const { tags = [] } = world.models.find((entry) => entry.name === name) ?? {};
  return { act: "tag", model: name, tags, tag: "urgent" };
}
