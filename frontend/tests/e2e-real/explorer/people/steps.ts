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

/** What somebody tries without the right to do it, and the thing that they try it on. */
type Overstep = { person: string } & (
  | { model: string; tries: "rename" | "delete" }
  | { document: string; collection: string | null; tries: "rename" | "delete" }
  | { set: string; tries: "rename" | "delete" }
  | { collection: string; tries: "delete" | "raise" }
);

export type PeopleStep = StepOf<PeopleSteps>;

/** The page where an administrator says who may do what. */
export type PeoplePlace = { page: "access" };

/** Who else has an account in every installation, and none of the rights of an administrator. */
export const PEOPLE = ["robin", "kim"];
