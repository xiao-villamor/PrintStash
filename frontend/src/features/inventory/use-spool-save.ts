import { useState } from "react";

import { isUnknownOutcome, parseApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import type { Spool } from "@/types/inventory";

import { useLatestSpool, useSpoolWrite, type SpoolWrite } from "./queries";
import type { InventoryText } from "./text";

export type SaveProblem =
  | { kind: "conflict"; latest: Spool }
  | { kind: "refused"; message: string };

/** Saves one dialog's change and keeps the draft open when it is not confirmed. */
export function useSpoolSave(text: InventoryText, onSaved: () => void) {
  const { mutateAsync } = useSpoolWrite();
  const readLatest = useLatestSpool();
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<SaveProblem | null>(null);

  async function explain(write: SpoolWrite, error: Error): Promise<SaveProblem> {
    const { code } = parseApiError(error);
    if (code === "spool_tag_ambiguous") return { kind: "refused", message: text("tagAmbiguous") };
    if (code === "spool_tag_mismatch") return { kind: "refused", message: text("tagMismatch") };
    if (code === "spool_tag_in_use") return { kind: "refused", message: text("tagTaken") };
    if (isUnknownOutcome(error)) return { kind: "refused", message: text("unconfirmed") };
    if (parseApiError(error).status === 409 && write.kind !== "create") {
      const latest = await readLatest(write.id).catch(() => null);
      if (latest?.archived && write.kind === "weigh")
        return { kind: "refused", message: uiText("materials.error.archived") };
      if (latest && latest.revision !== write.revision) return { kind: "conflict", latest };
    }
    return { kind: "refused", message: userMessage(error) };
  }

  async function save(write: SpoolWrite) {
    if (saving) return;
    const session = getSessionVersion();
    const current = () => session === getSessionVersion();
    setSaving(true);
    setProblem(null);
    try {
      await mutateAsync(write);
      if (current()) onSaved();
    } catch (error) {
      const found = await explain(write, error instanceof Error ? error : new Error(String(error)));
      if (current()) setProblem(found);
    } finally {
      setSaving(false);
    }
  }

  return { save, saving, problem, dismissProblem: () => setProblem(null) };
}
