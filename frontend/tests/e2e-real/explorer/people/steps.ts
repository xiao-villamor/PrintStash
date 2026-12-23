import type { Role } from "../../observer/world.ts";
import type { Plain, StepOf } from "../act.ts";

/** What a step about people and their rights holds, for each act. */
export type PeopleSteps = {
  "come-in": { person: string | null };
  "open-access": Plain;
  grant: { person: string; collection: string; role: Role; deep: boolean };
  "grant-all": { person: string; role: Role };
  withdraw: { person: string; collection: string };
  overstep: Overstep;
};

/**
 * What somebody tries without the right to it: to change a thing or to delete it, to put a new one
 * into a collection or an old one of their own, and to give a role to themselves or to another.
 */
type Overstep = { person: string } & (
  | { model: string; tries: "rename" | "delete" }
  | { document: string; collection: string | null; tries: "rename" | "delete" }
  | { set: string; tries: "rename" | "delete" }
  | { collection: string; tries: "delete" | "raise" }
  | { collection: string | null; tries: "create" }
  | { collection: string; tries: "share"; to: string }
  | { model: string; to: string | null; tries: "move" }
);

export type PeopleStep = StepOf<PeopleSteps>;

/** The page where an administrator says who may do what. */
export type PeoplePlace = { page: "access" };

/** Who else has an account in every installation, and none of the rights of an administrator. */
export const PEOPLE = ["robin", "kim"];
