/** Explicit legacy-root enrollment keeps its reviewed role/path and private-session lifetime. */
import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { enrollStorageRoot } from "@/lib/api/config";
import { useAuth } from "@/lib/auth-context";
import { ApiError, parseApiError } from "@/lib/errors";
import { settingsSystemKeys } from "@/lib/queries/settings-system";
import { storageWriteStateKey } from "@/lib/queries/storage-write-state";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type { StorageRootRole, VaultConfigRead } from "@/types";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import { useLatest } from "@/lib/use-latest";

export interface ReviewedStorageRoot {
  role: StorageRootRole;
  path: string;
}
export function useStorageRootEnrollment() {
  const client = useQueryClient();
  const { user } = useAuth();
  const admin = useLatest(!!user?.is_superuser);
  const [session] = useState(getSessionVersion);
  const [pending, setPending] = useState(false);
  const lifecycle = useCommandLifecycle({
    onSessionChange: () => {
      setPending(false);
    },
  });
  async function enroll(target: ReviewedStorageRoot) {
    requireSessionVersion(session);
    if (!lifecycle.isLive() || lifecycle.isBusy())
      throw new DOMException("Storage enrollment unavailable", "AbortError");
    const controller = lifecycle.begin();
    setPending(true);
    function assertCurrent() {
      requireSessionVersion(session);
      controller.signal.throwIfAborted();
      if (!lifecycle.isLive()) throw new DOMException("Storage view disposed", "AbortError");
      if (!admin.current) throw new ApiError(403, "forbidden", "forbidden");
    }
    function assertReviewed() {
      assertCurrent();
      const projection = client.getQueryState<VaultConfigRead>(queryKeys.vaultConfig);
      if (projection?.status === "error") throw projection.error;
      const cfg = projection?.data;
      const path = target.role === "data" ? cfg?.data_dir : cfg?.thumb_dir;
      if (!cfg || cfg.storage_backend !== "local" || path !== target.path)
        throw new ApiError(409, "storage_review_changed", "storage_review_changed");
    }
    try {
      assertReviewed();
      const receipt = await enrollStorageRoot(target.role, target.path, {
        signal: controller.signal,
      });
      assertCurrent();
      void client.invalidateQueries({ queryKey: settingsSystemKeys.health, exact: true });
      void client.invalidateQueries({ queryKey: storageWriteStateKey });
      return receipt;
    } catch (error) {
      if (
        session === getSessionVersion() &&
        !controller.signal.aborted &&
        [401, 403, 404].includes(parseApiError(error).status)
      )
        void client.invalidateQueries({ queryKey: queryKeys.vaultConfig, exact: true });
      throw error;
    } finally {
      if (lifecycle.end(controller)) {
        if (lifecycle.isCurrent(session)) setPending(false);
      }
    }
  }
  return { enroll, pending };
}
