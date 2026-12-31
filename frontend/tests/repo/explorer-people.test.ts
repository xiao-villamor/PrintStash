/**
 * What somebody has no right to must be refused, and only a refusal may count as one. A step that
 * is offered to somebody who may not do it blames a sound product.
 */
import { describe, expect, it } from "vitest";
import type { Desk } from "../e2e-real/explorer/act";
import { isAllowed } from "../e2e-real/explorer/colleague";
import type { Bare, Situation } from "../e2e-real/explorer/domains";
import { intentOf, offersFor, outcomeOf } from "../e2e-real/explorer/offers";
import { peopleActs } from "../e2e-real/explorer/people/acts";
import type { PeopleSteps } from "../e2e-real/explorer/people/steps";
import type { Stored } from "../e2e-real/observer/judge";
import { worldFor } from "../e2e-real/observer/people";
import type { Model, Role, World } from "../e2e-real/observer/world";

type Overstep = PeopleSteps["overstep"];
const model = (id: number, name: string, collection: string | null) => ({
  id,
  name,
  description: "",
  tags: [],
  collection,
  favorite: false,
  files: [],
});
const models: (Model & { id: number })[] = [model(1, "anvil", null), model(2, "clamp", "tools")];
const worldOf = (role: Role | null, person: string | null = "robin"): World => ({
  models,
  trash: [],
  purged: [],
  collections: ["attic", "tools"],
  trashedCollections: [],
  orders: [],
  people: [
    {
      name: "robin",
      grants: role ? [{ collection: "tools", role, deep: true }] : [],
      views: [],
    },
    { name: "kim", grants: [], views: [] },
  ],
  person,
});

describe("somebody who is no administrator", () => {
  it.each<{ role: Role; allowed: boolean }>([
    { role: "view", allowed: false },
    { role: "edit", allowed: false },
    { role: "admin", allowed: true },
  ])("may delete a collection with the role $role: $allowed", ({ role, allowed }) => {
    const step: Bare = { act: "delete-collection", collection: "tools" };
    expect(isAllowed(step, worldOf(role))).toBe(allowed);
  });
  it.each<{ step: Bare }>([
    { step: { act: "grant", person: "kim", collection: "tools", role: "view", deep: true } },
    { step: { act: "grant-all", person: "kim", role: "view" } },
    { step: { act: "withdraw", person: "robin", collection: "tools" } },
    { step: { act: "purge", model: "clamp" } },
    { step: { act: "purge-several", models: ["clamp"] } },
  ])("may never $step.act", ({ step }) => {
    expect(isAllowed(step, worldOf("admin"))).toBe(false);
    expect(isAllowed(step, worldOf("admin", null))).toBe(true);
  });
});

const stored: Stored = {
  models: models.map((one) => ({ ...one, gcodes: 0, fileIds: [] })),
  trash: [],
  collections: [
    { id: 3, path: "attic", address: "attic" },
    { id: 4, path: "tools", address: "the-tools" },
  ],
  trashedCollections: [],
};

async function trying(step: Overstep, answer: string | null) {
  const asked: { method: string; path: string; body: unknown }[] = [];
  const people = JSON.stringify([
    { id: 8, username: "robin" },
    { id: 9, username: "kim" },
  ]);
  const desk: Desk = {
    stored,
    call: async (_method, path) =>
      new Response(path === "admin/users" ? people : "{}", { headers: { ETag: '"one"' } }),
    as: (person) => async (method, path, body) => {
      expect(person).toBe(step.person);
      asked.push({ method, path, body: body ? JSON.parse(String(body)) : null });
      if (answer !== null) throw new Error(`${method} ${path} answered ${answer}`);
      return new Response("{}");
    },
  };
  const act = peopleActs.overstep;
  if (act.does !== "change" || !act.byColleague) throw new Error("Nobody can try it");
  const error = await act.byColleague(desk, { act: "overstep", ...step }).then(
    () => null,
    (failure: Error) => failure,
  );
  return { asked, error };
}

describe("what somebody tries without the right to it", () => {
  const rename: Overstep = { person: "robin", model: "anvil", tries: "rename" };
  it.each([
    { answer: "403", isRefusal: true },
    { answer: "404", isRefusal: true },
    { answer: "400", isRefusal: false },
    { answer: "412", isRefusal: false },
    { answer: "500", isRefusal: false },
  ])("is refused by an answer $answer: $isRefusal", async ({ answer, isRefusal }) => {
    const { error } = await trying(rename, answer);
    expect(error === null).toBe(isRefusal);
  });
  it.each<{ step: Overstep; method: string; path: string; body: object | null }>([
    { step: rename, method: "PATCH", path: "models/1", body: { name: "Taken by robin" } },
    {
      step: { person: "robin", collection: "attic", tries: "create" },
      method: "POST",
      path: "documents",
      body: { name: "Taken by robin", collection_id: 3 },
    },
    {
      step: { person: "robin", collection: null, tries: "create" },
      method: "POST",
      path: "documents",
      body: { name: "Taken by robin", collection_id: null },
    },
    {
      step: { person: "robin", model: "clamp", to: "tools", tries: "move" },
      method: "PATCH",
      path: "models/2",
      body: { collection: "the-tools" },
    },
    {
      step: { person: "robin", collection: "attic", to: "kim", tries: "share" },
      method: "PUT",
      path: "collections/3/permissions/9",
      body: { role: "view", include_descendants: false },
    },
    {
      step: { person: "robin", collection: "attic", tries: "raise" },
      method: "PUT",
      path: "collections/3/permissions/8",
      body: { role: "admin", include_descendants: true },
    },
    {
      step: { person: "robin", collection: "attic", tries: "delete" },
      method: "DELETE",
      path: "collections/3?recursive=true",
      body: null,
    },
  ])("asks the public API to $step.tries: $method $path", async ({ step, ...request }) => {
    expect((await trying(step, "403")).asked).toEqual([request]);
  });
  it.each<{ step: Overstep; asks: object }>([
    {
      step: { person: "robin", collection: "attic", tries: "create" },
      asks: {
        do: "add-document",
        at: { collection: "attic" },
        document: { name: "Taken by robin", holds: "text", content: "" },
      },
    },
    {
      step: { person: "robin", model: "clamp", to: null, tries: "move" },
      asks: { do: "edit", models: ["clamp"], set: { collection: null } },
    },
    {
      step: { person: "robin", collection: "attic", to: "kim", tries: "share" },
      asks: {
        do: "grant",
        person: "kim",
        grant: { collection: "attic", role: "view", deep: false },
      },
    },
  ])("must change nothing when it is to $step.tries", ({ step, asks }) => {
    const tried: Bare = { act: "overstep", ...step };
    expect(intentOf(tried)).toEqual(asks);
    expect(outcomeOf({ act: "colleague", step: tried })).toBe("refused");
  });

  const situation = (role: Role | null, person: string | null = null): Situation => {
    const whole = worldOf(role, person);
    return {
      world: worldFor(whole),
      whole,
      place: { page: "library", collection: null, filtered: false },
      tabs: 1,
      back: false,
      forward: false,
      serial: 7,
      lost: null,
    };
  };
  const tries = (from: Situation) =>
    offersFor(from).flatMap(({ step, weight }) =>
      step.act === "colleague" && step.step.act === "overstep" ? [{ ...step.step, weight }] : [],
    );
  it("reaches into every collection that they may not edit", () => {
    const robins = tries(situation("edit")).filter(({ person }) => person === "robin");
    const into = (what: Overstep["tries"]) =>
      robins.flatMap((one) =>
        one.tries !== what
          ? []
          : "to" in one && what === "move"
            ? [one.to]
            : "collection" in one
              ? [one.collection]
              : [],
      );
    expect(into("create")).toEqual([null, "attic"]);
    expect(into("move")).toEqual([null, "attic"]);
    expect(into("share")).toEqual(["attic", "tools"]);
  });
  it("is likelier while one of them is at the browser", () => {
    const share = (person: string | null) =>
      tries(situation("edit", person)).reduce((sum, { weight }) => sum + weight, 0);
    expect(share("robin")).toBeGreaterThan(share(null));
  });
});
