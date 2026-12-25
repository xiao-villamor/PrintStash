import type { Artifact } from "../../observer/world.ts";
import type { StepOf } from "../act.ts";

type Collection = string | null;

/** What a step about multipart sets holds, for each act. A set groups Models and owns none. */
export type SetSteps = {
  "open-set": { set: string; collection: Collection };
  "new-set": { set: string; collection: Collection; description: string; models: string[] };
  "rename-set": { set: string; to: string };
  "describe-set": { set: string; text: string };
  "add-part": { set: string; model: string; part: string };
  "add-variant": { set: string; model: string; part: string };
  "remove-part": { set: string; part: string };
  "raise-part": { set: string; part: string };
  "count-part": { set: string; part: string; quantity: number };
  "tag-set": { set: string; collection: Collection; tag: string };
  "star-set": { set: string; collection: Collection; on: boolean };
  "move-set": { set: string; from: Collection; to: Collection };
  "cover-set": { set: string; image: Artifact };
  "uncover-set": { set: string };
  "trash-set": { set: string; collection: Collection };
  "restore-set": { set: string };
  "purge-set": { set: string };
};

export type SetStep = StepOf<SetSteps>;
export type SetPlace = { page: "set"; set: string };
