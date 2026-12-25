import type { Desk } from "../act.ts";

const CONTRACT = { "X-PrintStash-Edit-Contract": "conditional-v1" };

/** What the public API changes in a Model. A collection is given by its address. */
export type Change = {
  name?: string;
  description?: string;
  tags?: string[];
  collection?: string;
  source_url?: string;
};

/** The identity of something that the colleague knows by its name. */
export function idOf({ stored }: Desk, kind: "model" | "trash" | "collection", name: string) {
  const lists = {
    model: stored.models,
    trash: stored.trash,
    collection: stored.collections.map(({ id, path }) => ({ id, name: path })),
  };
  const found = lists[kind].find((entry) => entry.name === name);
  if (!found) throw new Error(`The colleague finds no ${name}`);
  return found.id;
}

/** Change a Model as it is stored now. */
export async function editModel(call: Desk["call"], id: number, change: Change): Promise<void> {
  const tag = (await call("GET", `models/${id}`)).headers.get("ETag") ?? "";
  await call("PATCH", `models/${id}`, JSON.stringify(change), { "If-Match": tag, ...CONTRACT });
}

/** Change a Model that is known by its name. */
export const edit = (desk: Desk, model: string, change: Change): Promise<void> =>
  editModel(desk.call, idOf(desk, "model", model), change);
