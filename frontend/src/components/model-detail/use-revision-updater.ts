"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { getSessionVersion } from "@/lib/session-transport";

import { deleteFileRevision, updateFileRevision } from "@/lib/api";
import { libraryWrite, savedEntry } from "@/lib/library-changes";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import { useRequireAuth } from "@/lib/use-require-auth";
import { FileRead, FileRevisionUpdate, ModelRead } from "@/types";

/**
 * Shared revision mutation: auth gating, per-file saving indicator, toasts.
 * Used by the Overview card quick actions and the Revisions tab editor.
 */
export function useRevisionUpdater(
  modelId: number,
  onModel: (model: ModelRead) => void | Promise<boolean>,
) {
  const auth = useRequireAuth();
  const client = useQueryClient();
  const [saving, setSaving] = useState<number | null>(null);

  async function update(file: FileRead, patch: FileRevisionUpdate): Promise<boolean> {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return false;
    }
    const session = getSessionVersion();
    setSaving(file.id);
    try {
      const result = await libraryWrite(client, savedEntry(client, "model"), () =>
        updateFileRevision(modelId, file.id, patch),
      );
      if (session !== getSessionVersion()) return false;
      const accepted = await onModel(result);
      if (session !== getSessionVersion() || accepted === false) return false;
      toast.success(uiText("revision.updateSuccess"));
      return true;
    } catch (e) {
      if (session === getSessionVersion()) toast.error(e);
      return false;
    } finally {
      if (session === getSessionVersion()) setSaving(null);
    }
  }

  async function remove(file: FileRead): Promise<boolean> {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return false;
    }
    const session = getSessionVersion();
    setSaving(file.id);
    try {
      const result = await libraryWrite(client, savedEntry(client, "model"), () =>
        deleteFileRevision(modelId, file.id),
      );
      if (session !== getSessionVersion()) return false;
      const accepted = await onModel(result);
      if (session !== getSessionVersion() || accepted === false) return false;
      toast.success(uiText("revision.deleteSuccess"));
      return true;
    } catch (e) {
      if (session === getSessionVersion()) toast.error(e);
      return false;
    } finally {
      if (session === getSessionVersion()) setSaving(null);
    }
  }

  return { auth, saving, update, remove };
}
