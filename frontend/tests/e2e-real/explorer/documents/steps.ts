import type { Artifact, Shelf } from "../../observer/world.ts";
import type { StepOf } from "../act.ts";

/** What a step about documents holds, for each act. A document is with a Model or in a collection. */
export type DocumentSteps = {
  "open-documents": { collection: string | null };
  "show-models": { collection: string | null };
  "open-attachments": { model: string };
  "open-document": { document: string } & Shelf;
  "write-document": { document: string; text: string } & Shelf;
  "attach-file": { document: string; file: Artifact } & Shelf;
  "edit-document": { document: string; text: string } & Shelf;
  "rename-document": { document: string; to: string } & Shelf;
  "add-image": { document: string; text: string; image: Artifact } & Shelf;
  "trash-document": { document: string } & Shelf;
  "restore-document": { document: string } & Shelf;
  "purge-document": { document: string } & Shelf;
};

export type DocumentStep = StepOf<DocumentSteps>;

export type DocumentPlace =
  | { page: "documents"; collection: string | null }
  | { page: "document"; document: string };
