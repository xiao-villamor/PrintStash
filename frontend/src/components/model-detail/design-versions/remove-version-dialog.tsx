import { useState } from "react";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { parseApiError } from "@/lib/errors";
import { uiText, type MessageKey } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { DesignVersionRead } from "@/types";
import { versionTag } from "./version-format";

const REFUSALS = new Map<string, MessageKey>([
  ["design_version_active_remove", "designVersions.removeActive"],
  ["design_version_has_children", "designVersions.removeHasChildren"],
  ["design_version_has_revisions", "designVersions.removeHasRevisions"],
  ["design_version_has_prints", "designVersions.removeHasPrints"],
  ["design_version_shared", "designVersions.removeShared"],
]);

/**
 * Takes back a version added by mistake. Its files are deleted and its
 * geometry is released for the Model it belongs to; the server refuses a
 * version the history depends on. Storage that asks for a destructive
 * confirmation gets one more explicit step.
 */
export function RemoveVersionDialog({
  version,
  remove,
  onClose,
  onRemoved,
}: {
  version: DesignVersionRead;
  remove: (versionId: number, confirmStorageRisk: boolean) => Promise<void>;
  onClose: () => void;
  onRemoved: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [storageRisk, setStorageRisk] = useState(false);
  const tag = versionTag(version);
  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await remove(version.id, storageRisk);
      toast.success(uiText("designVersions.removed", { version: tag }));
      onRemoved();
    } catch (cause) {
      const code = parseApiError(cause).code ?? "";
      if (code === "storage_risk_confirmation_required") {
        setStorageRisk(true);
        setError(uiText("designVersions.removeStorageRisk"));
      } else {
        setError(uiText(REFUSALS.get(code) ?? "designVersions.removeFailed", { version: tag }));
      }
    } finally {
      setBusy(false);
    }
  }
  return (
    <ConfirmModal
      open
      variant="destructive"
      busy={busy}
      onClose={() => {
        if (!busy) onClose();
      }}
      onConfirm={() => void confirm()}
      title={uiText("designVersions.removeTitle", { version: tag })}
      description={uiText("designVersions.removeDescription", { version: tag })}
      confirmLabel={
        storageRisk
          ? uiText("designVersions.removeAnyway")
          : uiText("designVersions.remove", { version: tag })
      }
    >
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </ConfirmModal>
  );
}
